// Takes the place of display/lcd_display.h: keeps what the firmware shows.
#pragma once

#include "display/display.h"
#include "sim_box.h"

class SpiLcdDisplay : public Display {
public:
    SpiLcdDisplay(esp_lcd_panel_io_handle_t, esp_lcd_panel_handle_t, int width, int height, int, int, bool, bool,
                  bool) {
        width_ = width;
        height_ = height;
    }
    void SetStatus(const char* status) override { Show(sim_box.status, status); }
    void ShowNotification(const char* text, int) override { Show(sim_box.notification, text); }
    void ShowNotification(const std::string& text, int) override { Show(sim_box.notification, text.c_str()); }
    bool SetEmotion(const char* emotion) override {
        Show(sim_box.face, emotion);
        return true;
    }
    void SetChatMessage(const char* role, const char* content) override {
        Show(sim_box.message_role, role);
        Show(sim_box.message, content);
    }
    void ClearChatMessages() override { Show(sim_box.message, ""); }
    void UpdateStatusBar(bool) override {}
    void SetPowerSaveMode(bool) override {}
    void SetTheme(Theme*) override {}

private:
    static void Show(std::string& where, const char* text) {
        std::lock_guard lock(sim_box.mutex);
        where = text == nullptr ? "" : text;
    }
    bool Lock(int) override { return true; }
    void Unlock() override {}
};
