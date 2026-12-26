#include "core_only_network.h"

#include "core_address.h"
#include "settings.h"

#include <esp_log.h>
#include <esp_random.h>
#include <http_client.h>

#include <atomic>
#include <cstdint>
#include <utility>

#define TAG "CoreOnlyNetwork"

namespace {

std::atomic<unsigned> refusals = 0;

NetworkError Refused() { return NetworkError::NetworkUnavailable(); }

// Connects to the core's address and port and to nothing else. This is the check that every
// connection passes, whichever part of the firmware asks for it.
class CoreTcp : public Tcp {
public:
    explicit CoreTcp(std::unique_ptr<Tcp> inner) : inner_(std::move(inner)) {}
    ~CoreTcp() override { Disconnect(); }

    NetworkResult<> Connect(const std::string& host, int port) override {
        auto core = ParseCoreAddress(CoreOnlyNetwork::CoreUrl());
        if (!core || host != core->host || port != core->port) {
            ESP_LOGE(TAG, "Refused a connection that does not go to the core");
            return Fail(Refused());
        }
        auto result = inner_->Connect(host, port);
        connected_ = result.has_value();
        if (!inner_->connected()) {
            connected_ = false;  // Closed again before the line above.
        }
        return result;
    }
    void Disconnect() override {
        connected_ = false;
        inner_->Disconnect();
    }
    int Send(const std::string& data) override {
        // Only a conversation begins with GET, see CoreHttp.
        if (data.starts_with("GET ")) {
            answer_.clear();
            awaits_answer_ = true;
        }
        return inner_->Send(data);
    }
    void OnStream(std::function<void(const std::string& data)> callback) override {
        inner_->OnStream([this, callback = std::move(callback)](const std::string& data) {
            CountRefusal(data);
            if (callback) {
                callback(data);
            }
        });
    }
    void OnDisconnected(std::function<void()> callback) override {
        inner_->OnDisconnected([this, callback = std::move(callback)]() {
            connected_ = false;
            if (callback) {
                callback();
            }
        });
    }

private:
    // The answer begins with "HTTP/1.1 " and three digits.
    void CountRefusal(const std::string& data) {
        constexpr size_t kStatusEnd = 12;
        if (!awaits_answer_) {
            return;
        }
        answer_ += data.substr(0, kStatusEnd - answer_.size());
        if (answer_.size() == kStatusEnd) {
            awaits_answer_ = false;
            refusals += answer_.ends_with(" 401") || answer_.ends_with(" 403") ? 1 : 0;
        }
    }

    std::unique_ptr<Tcp> inner_;
    std::atomic<bool> awaits_answer_ = false;
    std::string answer_;  // Used by the receive task once the request is on its way.
};

// Shows the core that the body which fetches the token is the one that showed the code. Made up
// for one pairing and gone with its end. Until then it is in the flash, so that a restart in
// between does not matter. The rest of the firmware knows nothing of it.
//
// Used by the activation task only, as is the variable below.
std::string pairing_secret;

const std::string& PairingSecret() {
    if (pairing_secret.empty()) {
        pairing_secret = Settings("pebbo").GetString("pairing");
    }
    if (pairing_secret.empty()) {
        uint8_t random[32];  // From the chip's noise source, because the Wi-Fi is on by now.
        esp_fill_random(random, sizeof(random));
        for (uint8_t byte : random) {
            pairing_secret += "0123456789abcdef"[byte >> 4];
            pairing_secret += "0123456789abcdef"[byte & 15];
        }
    }
    return pairing_secret;
}

// The core does not know the secret yet. This firmware is not paired with such a core.
bool core_is_too_old = false;

constexpr const char* kCoreIsTooOld =
    R"({"activation":{"code":"","message":"Der Pebbo-Core ist zu alt zum Koppeln. Aktualisiere ihn."}})";

// Asks the core for its settings and for the result of pairing, at these two addresses only.
// So downloads of firmware, faces or announcements fail, even from the core.
class CoreHttp : public HttpClient {
public:
    using HttpClient::HttpClient;

    NetworkResult<> Open(const std::string& method, const std::string& url) override {
        auto core = CoreOnlyNetwork::CoreUrl();
        if (method != "POST" ||
            (url != core && url != core + "activate")) {
            ESP_LOGE(TAG, "Refused a request that is not for the core");
            return Http::Fail(Refused());
        }
        asks_for_settings_ = url == core;
        if (!asks_for_settings_ && core_is_too_old) {
            return Http::Fail(Refused());  // Its yes would lead back to the same answer at once.
        }
        SetHeader("Pairing-Secret", PairingSecret());
        if (auto token = Settings("websocket").GetString("token"); !token.empty()) {
            SetHeader("Authorization", "Bearer " + token);
        }
        return HttpClient::Open(method, url);
    }

    std::string ReadAll() override {
        auto answer = HttpClient::ReadAll();
        if (!asks_for_settings_ || answer.empty()) {
            return answer;
        }
        // Which answer it is: "code", "token" or "none" of them.
        auto kind = GetResponseHeader("Pebbo-Pairing");
        if (kind == "code") {
            Settings settings("pebbo", true);
            if (settings.GetString("pairing") != PairingSecret()) {
                settings.SetString("pairing", PairingSecret());
            }
        } else if (kind == "token") {
            Settings("pebbo", true).EraseKey("pairing");
            pairing_secret.clear();
        }
        // A core from before this exchange still talks to a body that has the right token.
        auto token = Settings("websocket").GetString("token");
        core_is_too_old = kind.empty() && (token.empty() || !answer.contains('"' + token + '"'));
        return core_is_too_old ? kCoreIsTooOld : answer;
    }

private:
    bool asks_for_settings_ = false;
};

class NoTcp : public Tcp {
public:
    NetworkResult<> Connect(const std::string&, int) override { return Fail(Refused()); }
    void Disconnect() override {}
    int Send(const std::string&) override { return -1; }
};

class NoUdp : public Udp {
public:
    NetworkResult<> Connect(const std::string&, int) override { return Fail(Refused()); }
    void Disconnect() override {}
    int Send(const std::string&) override { return -1; }
};

class NoMqtt : public Mqtt {
public:
    NetworkResult<> Connect(const std::string, int, const std::string, const std::string,
                            const std::string) override {
        return Fail(Refused());
    }
    void Disconnect() override {}
    bool Publish(const std::string, const std::string, int) override { return false; }
    bool Subscribe(const std::string, int) override { return false; }
    bool Unsubscribe(const std::string) override { return false; }
    bool IsConnected() override { return false; }
};

}  // namespace

unsigned CoreOnlyNetwork::Refusals() { return refusals; }

void CoreOnlyNetwork::ForgetOtherServers() {
    Settings("wifi", true).EraseKey("ota_url");
    // The token belongs to the server it came from.
    Settings websocket("websocket", true);
    if (auto server = ParseCoreSocket(websocket.GetString("url"));
        !server || server != ParseCoreAddress(CoreUrl())) {
        websocket.EraseAll();
    }
    Settings("mqtt", true).EraseAll();
    Settings("assets", true).EraseKey("download_url");
}

std::unique_ptr<Http> CoreOnlyNetwork::CreateHttp(int connect_id) {
    return std::make_unique<CoreHttp>(this, connect_id);
}

std::unique_ptr<Tcp> CoreOnlyNetwork::CreateTcp(int connect_id) {
    return std::make_unique<CoreTcp>(inner_.CreateTcp(connect_id));
}

std::unique_ptr<WebSocket> CoreOnlyNetwork::CreateWebSocket(int connect_id) {
    return std::make_unique<WebSocket>(this, connect_id);
}

std::unique_ptr<Tcp> CoreOnlyNetwork::CreateSsl(int) { return std::make_unique<NoTcp>(); }
std::unique_ptr<Udp> CoreOnlyNetwork::CreateUdp(int) { return std::make_unique<NoUdp>(); }
std::unique_ptr<Mqtt> CoreOnlyNetwork::CreateMqtt(int) { return std::make_unique<NoMqtt>(); }
