// The body's network: every connection the firmware opens goes through here, and only the
// Pebbo core is ever reached. See docs/devices.md, "What the firmware can reach".
#pragma once

#include <esp_network.h>
#include <network_interface.h>
#include <sdkconfig.h>

#include <memory>
#include <string>

class CoreOnlyNetwork : public NetworkInterface {
public:
    // Removes servers that another firmware, an earlier build or the setup page left in the
    // settings, with their tokens. The pairing with this core stays. Nothing depends on this
    // for safety, because saved servers are never used. Call once at start, after NVS is ready.
    static void ForgetOtherServers();

    // The core that was named when the firmware was built. No setting can change it: another
    // address at home is still not a server that anyone agreed to.
    static std::string CoreUrl() { return CONFIG_OTA_URL; }

    // How often the core refused to open a conversation (401 or 403 instead of 101) since the
    // start. It does that for a body that is not paired. Silence, another error or a conversation
    // that it ends later does not count.
    static unsigned Refusals();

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
