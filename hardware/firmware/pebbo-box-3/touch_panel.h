// The touch panel over the BOX-3's display (GT911), read only for taps.
#pragma once

#include <driver/i2c_master.h>

class TouchPanel {
public:
    explicit TouchPanel(i2c_master_bus_handle_t bus) : bus_(bus) {}

    // Whether a finger or the red circle was newly touched since the last call. Call it about
    // ten times a second. A body whose panel does not answer works without touch.
    bool Tapped();

private:
    bool Find();

    i2c_master_bus_handle_t bus_;
    i2c_master_dev_handle_t panel_ = nullptr;
    int errors_ = 0;
    bool touched_ = false;
};
