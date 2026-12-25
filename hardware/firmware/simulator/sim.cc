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

// The board looks after its conversation once a second (its "pulse"). This lets a click arrive
// together with a pulse, so that the main task takes both at once and in this order, or right
// after the main task has dealt with the pulse and before it does anything else. By chance that
// happens once in a long while; a test must not wait for it.
static std::atomic<int> click_with_pulse = 0;  // The pulse to wait for, or 0.
static std::atomic<bool> click_after_pulse = false;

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

void sim_pulse(const std::function<void()>& pulse) {
    static int idle = 0;  // Pulses in a row that found the body idle.
    auto& app = Application::GetInstance();
    idle = app.GetDeviceState() == kDeviceStateIdle ? idle + 1 : 0;
    if (click_with_pulse == 0 || idle < click_with_pulse) {
        pulse();
        return;
    }
    click_with_pulse = 0;
    Hold before;
    before.wait();
    pulse();
    if (click_after_pulse) {
        Hold after;
        before.release();
        after.wait();
        sim_press(BUTTON_SINGLE_CLICK);
        after.release();
    } else {
        sim_press(BUTTON_SINGLE_CLICK);
        before.release();
    }
    sim_event("clicked");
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
        } else if (command == "click-with-pulse" || command == "click-after-pulse") {
            click_after_pulse = command == "click-after-pulse";
            click_with_pulse = std::stoi(argument);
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
