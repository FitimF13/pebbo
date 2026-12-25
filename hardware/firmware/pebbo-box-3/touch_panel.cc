#include "touch_panel.h"

#include <esp_log.h>

#define TAG "TouchPanel"

namespace {

constexpr int kTimeoutMs = 20;
constexpr int kMaxErrors = 10;
// The panel chooses one of these when it is reset together with the display.
constexpr uint16_t kAddresses[] = {0x5D, 0x14};
// Status register: bit 7 says that there is news, bit 4 that a key is held (the red circle),
// bits 0 to 3 count the fingers. Writing 0 asks for the next news.
constexpr uint8_t kStatus[] = {0x81, 0x4E};
constexpr uint8_t kNextStatus[] = {0x81, 0x4E, 0};

}  // namespace

bool TouchPanel::Find() {
    for (auto address : kAddresses) {
        if (i2c_master_probe(bus_, address, kTimeoutMs) == ESP_OK) {
            i2c_device_config_t config = {};
            config.dev_addr_length = I2C_ADDR_BIT_LEN_7;
            config.device_address = address;
            config.scl_speed_hz = 400 * 1000;
            return i2c_master_bus_add_device(bus_, &config, &panel_) == ESP_OK;
        }
    }
    return false;
}

bool TouchPanel::Tapped() {
    if (errors_ >= kMaxErrors) {
        return false;
    }
    uint8_t status = 0;
    if ((panel_ == nullptr && !Find()) ||
        i2c_master_transmit_receive(panel_, kStatus, sizeof(kStatus), &status, 1, kTimeoutMs) !=
            ESP_OK) {
        if (++errors_ == kMaxErrors) {
            ESP_LOGW(TAG, "The touch panel does not answer; going on without it");
        }
        return false;
    }
    errors_ = 0;
    if ((status & 0x80) == 0) {
        return false;
    }
    i2c_master_transmit(panel_, kNextStatus, sizeof(kNextStatus), kTimeoutMs);
    bool before = touched_;
    touched_ = (status & 0x1F) != 0;
    return touched_ && !before;
}
