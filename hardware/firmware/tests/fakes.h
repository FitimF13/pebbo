// Stands in for ESP-IDF, the saved settings and the network library in network_guard.cc. The
// fake network writes down each connection that it would open and never opens one.
#pragma once

#include <atomic>
#include <expected>
#include <functional>
#include <iostream>
#include <map>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#define ESP_LOGE(...)
#define ESP_LOGW(...)

struct NetworkError {
    static NetworkError NetworkUnavailable() { return {}; }
};
template <typename T = void>
using NetworkResult = std::expected<T, NetworkError>;

inline std::map<std::string, std::map<std::string, std::string>> flash;

class Settings {
public:
    explicit Settings(const std::string& space, bool write = false) : space_(space), write_(write) {}
    std::string GetString(const std::string& key) { return flash[space_][key]; }
    void EraseKey(const std::string& key) {
        if (write_) flash[space_].erase(key);
    }
    void EraseAll() {
        if (write_) flash[space_].clear();
    }

private:
    std::string space_;
    bool write_;
};

class Connection {
public:
    virtual ~Connection() = default;
    virtual NetworkResult<> Connect(const std::string& host, int port) = 0;
    virtual void Disconnect() = 0;
    virtual int Send(const std::string& data) = 0;
    bool connected() const { return connected_; }

protected:
    NetworkResult<> Fail(NetworkError error) { return std::unexpected(error); }
    std::atomic<bool> connected_ = false;
};
class Tcp : public Connection {
public:
    virtual void OnStream(std::function<void(const std::string&)>) {}
    virtual void OnDisconnected(std::function<void()>) {}
};
class Udp : public Connection {};

class Mqtt {
public:
    virtual ~Mqtt() = default;
    virtual NetworkResult<> Connect(const std::string, int, const std::string, const std::string,
                                    const std::string) = 0;
    virtual void Disconnect() = 0;
    virtual bool Publish(const std::string, const std::string, int qos = 0) = 0;
    virtual bool Subscribe(const std::string, int qos = 0) = 0;
    virtual bool Unsubscribe(const std::string) = 0;
    virtual bool IsConnected() = 0;

protected:
    NetworkResult<> Fail(NetworkError error) { return std::unexpected(error); }
};

class Http {
public:
    virtual ~Http() = default;
    virtual NetworkResult<> Open(const std::string& method, const std::string& url) = 0;

protected:
    NetworkResult<> Fail(NetworkError error) { return std::unexpected(error); }
};
class WebSocket;

class NetworkInterface {
public:
    virtual ~NetworkInterface() = default;
    virtual std::unique_ptr<Http> CreateHttp(int id = -1) = 0;
    virtual std::unique_ptr<Tcp> CreateTcp(int id = -1) = 0;
    virtual std::unique_ptr<Tcp> CreateSsl(int id = -1) = 0;
    virtual std::unique_ptr<Udp> CreateUdp(int id = -1) = 0;
    virtual std::unique_ptr<Mqtt> CreateMqtt(int id = -1) = 0;
    virtual std::unique_ptr<WebSocket> CreateWebSocket(int id = -1) = 0;
};

// Like the real clients, these two get their connection from the network they belong to.
inline NetworkResult<> OpenUrl(NetworkInterface* network, const std::string& url) {
    auto start = url.find("://") + 3;
    auto authority = url.substr(start, url.find('/', start) - start);
    auto colon = authority.find(':');
    int port = colon == std::string::npos ? 80 : std::stoi(authority.substr(colon + 1));
    return network->CreateTcp()->Connect(authority.substr(0, colon), port);
}
class HttpClient : public Http {
public:
    HttpClient(NetworkInterface* network, int) : network_(network) {}
    NetworkResult<> Open(const std::string&, const std::string& url) override {
        return OpenUrl(network_, url);
    }

private:
    NetworkInterface* network_;
};
class WebSocket {
public:
    WebSocket(NetworkInterface* network, int) : network_(network) {}
    NetworkResult<> Connect(const char* url) { return OpenUrl(network_, url); }

private:
    NetworkInterface* network_;
};

// What the core answers to the next request, in the pieces in which it arrives.
inline std::vector<std::string> answer;

class FakeTcp : public Tcp {
public:
    NetworkResult<> Connect(const std::string& host, int port) override {
        std::cout << "opens " << host << ":" << port << "\n";
        connected_ = true;
        return {};
    }
    void Disconnect() override { connected_ = false; }
    void OnStream(std::function<void(const std::string&)> callback) override { callback_ = callback; }
    int Send(const std::string& data) override {
        for (auto& piece : std::exchange(answer, {})) {
            callback_(piece);
        }
        return static_cast<int>(data.size());
    }

private:
    std::function<void(const std::string&)> callback_;
};
class EspNetwork {
public:
    std::unique_ptr<Tcp> CreateTcp(int) { return std::make_unique<FakeTcp>(); }
};
