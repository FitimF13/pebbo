#include "core_only_network.h"

#include "core_address.h"
#include "settings.h"

#include <esp_log.h>
#include <http_client.h>

#include <atomic>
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
        return HttpClient::Open(method, url);
    }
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
