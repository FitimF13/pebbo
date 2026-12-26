// Runs the firmware on this computer. Commands arrive on standard input, one per line;
// everything it does leaves on standard output as one JSON object per line.
#include <atomic>
#include <future>
#include <iostream>
#include <memory>
#include <thread>

#include "application.h"
#include "board.h"
#include "sim_box.h"
#include "sim_host.h"

static std::string number(const char* name, long long value) {
    return ",\"" + std::string(name) + "\":" + std::to_string(value);
}
static std::string flag(const char* name, bool value) {
    return ",\"" + std::string(name) + "\":" + (value ? "true" : "false");
}

static void look() {
    auto state = DeviceStateMachine::GetStateName(Application::GetInstance().GetDeviceState());
    std::lock_guard lock(sim_box.mutex);
    std::string light;
    for (auto pixel : sim_box.light) {
        light += (light.empty() ? "" : ",") + std::to_string(pixel);
    }
    sim_event("look", "\"state\":" + sim_json(state) + ",\"status\":" + sim_json(sim_box.status) + ",\"face\":" +
                          sim_json(sim_box.face) + ",\"message\":" + sim_json(sim_box.message) + ",\"light\":[" + light + "]" +
                          number("backlight", sim_box.backlight) + number("heard", sim_box.heard) +
                          number("played", sim_box.played) + number("peak", sim_box.peak) +
                          number("uptime", esp_timer_get_time() / 1000000) +
                          flag("microphone", sim_box.microphone_on) + flag("panel", sim_box.panel_on));
    sim_box.peak = 0;
}

// The board looks after its conversation once a second (its "pulse"). A test can stop that and
// ask for one pulse at a time, alone or with a click in the worst moment: together with the
// pulse, so that the main task takes both at once and in this order, or right after the main
// task has dealt with the pulse and before it does anything else.
static std::atomic<bool> pulses_off = false;
static std::function<void()> board_pulse;  // Used by the timer task only.

void sim_pulse(std::function<void()> pulse) {
    board_pulse = std::move(pulse);
    if (!pulses_off) {
        board_pulse();
    }
}

// Stops the main task when it gets here, until release() is called.
class Hold {
public:
    Hold() {
        Application::GetInstance().Schedule([reached = reached_, released = released_.get_future().share()]() {
            reached->set_value();
            released.wait();
        });
    }
    void wait() { reached_->get_future().wait(); }
    void release() { released_.set_value(); }

private:
    std::shared_ptr<std::promise<void>> reached_ = std::make_shared<std::promise<void>>();
    std::promise<void> released_;
};

static void one_pulse(const std::string& click) {
    Hold before;
    before.wait();  // Also no earlier pulse is waiting now, so the board does not skip this one.
    board_pulse();
    if (click == "after") {
        Hold after;
        before.release();
        after.wait();
        sim_press(BUTTON_SINGLE_CLICK);
        after.release();
    } else {
        if (click == "with") {
            sim_press(BUTTON_SINGLE_CLICK);
        }
        before.release();
    }
    Hold done;
    done.wait();
    done.release();
    sim_event("pulse");
}

// The last moment before a restart, in which somebody may press the button.
static std::atomic<bool> click_before_restart = false;

void sim_before_restart() {
    if (click_before_restart) {
        std::promise<void> pressed;
        sim_in_timer_task([&pressed] {
            sim_press(BUTTON_SINGLE_CLICK);
            pressed.set_value();
        });
        pressed.get_future().wait();
    }
}

// Asks the firmware's own network for something it must not reach.
static void probe(const std::string& kind, const std::string& target) {
    auto* network = Board::GetInstance().GetNetwork();
    bool ok = false;
    if (kind == "get" || kind == "post") {
        auto http = network->CreateHttp(0);
        ok = http->Open(kind == "get" ? "GET" : "POST", target).has_value();
    } else if (kind == "websocket") {
        ok = network->CreateWebSocket(1)->Connect(target.c_str()).has_value();
    } else {
        auto colon = target.rfind(':');
        auto host = target.substr(0, colon);
        int port = std::stoi(target.substr(colon + 1));
        ok = kind == "tcp"   ? network->CreateTcp(0)->Connect(host, port).has_value()
             : kind == "tls" ? network->CreateSsl(0)->Connect(host, port).has_value()
             : kind == "udp" ? network->CreateUdp(0)->Connect(host, port).has_value()
                             : network->CreateMqtt(0)->Connect(host, port, "sim", "", "").has_value();
    }
    sim_event("probe", "\"kind\":" + sim_json(kind) + ",\"target\":" + sim_json(target) + flag("ok", ok));
}

static void obey() {
    std::string line;
    while (std::getline(std::cin, line)) {
        if (!line.empty() && line.back() == '\r') {
            line.pop_back();
        }
        auto space = line.find(' ');
        auto command = line.substr(0, space);
        auto argument = space == std::string::npos ? "" : line.substr(space + 1);
        if (command == "look") {
            look();
        } else if (command == "click") {
            sim_button(BUTTON_SINGLE_CLICK);
        } else if (command == "hold") {
            sim_button(BUTTON_LONG_PRESS_START);
        } else if (command == "click-before-restart") {
            click_before_restart = true;
        } else if (command == "pulses") {
            pulses_off = argument == "off";
        } else if (command == "pulse") {
            sim_in_timer_task([argument] { one_pulse(argument); });
        } else if (command == "stall") {
            sim_box.stall = argument == "on";
        } else if (command == "tap") {
            std::lock_guard lock(sim_box.mutex);
            sim_box.touched = true;
        } else if (command == "tone") {
            std::lock_guard lock(sim_box.mutex);
            sim_box.tone = argument == "on";
        } else if (command == "wifi") {
            sim_wifi(argument == "on");
        } else if (command == "setup") {
            sim_wifi_setup(argument);
        } else if (command == "probe") {
            auto split = argument.find(' ');
            std::thread(probe, argument.substr(0, split), argument.substr(split + 1)).detach();
        } else {
            sim_event("unknown", "\"command\":" + sim_json(command));
        }
    }
    sim_exit(0);  // Whoever started the simulator is gone.
}

int main(int count, char** values) {
    for (int i = 1; i < count; i++) {
        std::string argument = values[i];
        auto equals = argument.find('=');
        auto name = argument.substr(0, equals);
        auto value = equals == std::string::npos ? "" : argument.substr(equals + 1);
        if (name == "--core") {
            sim_options.core_url = value;
        } else if (name == "--flash") {
            sim_options.flash = value;
        } else if (name == "--opus") {
            sim_options.opus = value;
        } else if (name == "--speed") {
            sim_options.speed = std::stod(value);
        } else if (name == "--restarted") {
            sim_options.restarted = true;
        } else if (name == "--no-wifi") {
            sim_options.wifi_known = false;
        } else if (name == "--wifi-off") {
            sim_box.wifi = false;
        } else if (name == "--no-touch") {
            sim_options.touch_panel = false;
        } else if (name == "--number") {
            sim_options.number = std::stoi(value);
        } else {
            fprintf(stderr, "unknown option %s\n", name.c_str());
            return 2;
        }
    }
    if (sim_options.core_url.empty() || sim_options.flash.empty() || !sim_load_library(sim_options.opus.c_str())) {
        fprintf(stderr,
                "usage: simulator --core=URL --flash=FILE --opus=LIBRARY [--speed=N] [--number=N] [--restarted] "
                "[--no-wifi] [--wifi-off] [--no-touch]\n");
        return 2;
    }
    auto& app = Application::GetInstance();
    app.Initialize();
    std::thread(obey).detach();
    app.Run();
}
