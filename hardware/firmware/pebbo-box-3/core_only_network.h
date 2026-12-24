// The body's network: every connection the firmware opens goes through here, and only the
// Pebbo core is ever reached. See docs/devices.md, "What the firmware can reach".
#pragma once

#include <esp_network.h>
#include <network_interface.h>

#include <memory>
#include <string>

class CoreOnlyNetwork : public NetworkInterface {
public:
    // Removes servers that another firmware or the setup page left in the settings, so the
    // body falls back to the core it was built for. Call once at start, after NVS is ready.
    static void ForgetOtherServers();

    // The core's address: the one from the setup page if it is at home, otherwise the one
    // the firmware was built for.
    static std::string CoreUrl();

    std::unique_ptr<Http> CreateHttp(int connect_id = -1) override;
    std::unique_ptr<Tcp> CreateTcp(int connect_id = -1) override;
    std::unique_ptr<WebSocket> CreateWebSocket(int connect_id = -1) override;
    // Pebbo needs none of these. They exist only to refuse.
    std::unique_ptr<Tcp> CreateSsl(int connect_id = -1) override;
    std::unique_ptr<Udp> CreateUdp(int connect_id = -1) override;
    std::unique_ptr<Mqtt> CreateMqtt(int connect_id = -1) override;

private:
    EspNetwork inner_;
};
