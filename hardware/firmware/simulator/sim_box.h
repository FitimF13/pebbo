// The fake body around the firmware: what the tests can see and do. See sim_idf.cc.
#pragma once

#include <atomic>
#include <cstdint>
#include <functional>
#include <mutex>
#include <string>
#include <vector>

struct SimOptions {
    std::string core_url;     // The address the firmware was "built" for.
    std::string flash;        // File that keeps the settings between restarts.
    std::string opus;         // Path of libopus.
    double speed = 1;         // How much faster than real time the body lives.
    int number = 1;           // Tells several bodies apart: the last byte of the MAC address.
    bool wifi_known = true;   // Whether a home network is saved.
    bool touch_panel = true;  // Whether the touch panel answers.
    bool restarted = false;   // Whether this start follows a restart of the firmware.
};
extern SimOptions sim_options;

struct SimBox {
    std::mutex mutex;
    // Display.
    std::string status, face, message;
    bool panel_on = false;
    int backlight = 0;  // 0 to 1023.
    // Light, as the chain last showed it.
    std::vector<uint32_t> light;
    // Sound.
    bool microphone_on = false, tone = false;
    long long heard = 0;   // Samples the firmware read from the microphone.
    long long played = 0;  // Samples it played,
    int peak = 0;          // and the loudest of them since the last look.
    // Network.
    bool wifi = true;
    std::atomic<bool> stall = false;  // Nothing can be sent, as if the core did not take it.
    // Touch: a contact that was not read yet.
    bool touched = false;
};
extern SimBox sim_box;

// One line of JSON on standard output. `fields` is the inside of the object.
void sim_event(const std::string& name, const std::string& fields = "");
std::string sim_json(const std::string& text);
// Runs in the task of the timers, as button and touch callbacks do.
void sim_in_timer_task(std::function<void()> function);
// A press of the button, and the event "pressed" as soon as the firmware's callback is back.
void sim_button(int event);
void sim_press(int event);  // Only from that task, without the event.
// Stands around the call of the board's timer that runs once a second.
void sim_pulse(std::function<void()> pulse);
void sim_before_restart();
void sim_wifi(bool on);
// The setup page: someone enters the home network, and a server that the page did not ask for.
void sim_wifi_setup(const std::string& server);
[[noreturn]] void sim_exit(int code);
