#include "core_only_network.h"

#include "core_address.h"
#include "settings.h"

#include <esp_log.h>
#include <http_client.h>
#include <sdkconfig.h>

#include <utility>

#define TAG "CoreOnlyNetwork"

namespace {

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
    int Send(const std::string& data) override { return inner_->Send(data); }
    void OnStream(std::function<void(const std::string& data)> callback) override {
        inner_->OnStream(std::move(callback));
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
    std::unique_ptr<Tcp> inner_;
};

// Asks the core for its settings and for the result of pairing. Downloads of firmware, faces
// or announcements and uploads of the screen do not exist for a Pebbo body, even from the core.
class CoreHttp : public HttpClient {
public:
    using HttpClient::HttpClient;

    NetworkResult<> Open(const std::string& method, const std::string& url) override {
        auto core = CoreOnlyNetwork::CoreUrl();
        if (!ParseCoreAddress(core) || method != "POST" ||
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

std::string CoreOnlyNetwork::CoreUrl() {
    auto saved = Settings("wifi").GetString("ota_url");
    return ParseCoreAddress(saved) ? saved : CONFIG_OTA_URL;
}

void CoreOnlyNetwork::ForgetOtherServers() {
    Settings wifi("wifi", true);
    if (auto saved = wifi.GetString("ota_url"); !saved.empty() && !ParseCoreAddress(saved)) {
        ESP_LOGW(TAG, "Forgetting a saved server that is not a core at home");
        wifi.EraseKey("ota_url");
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
