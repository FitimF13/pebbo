// Runs the firmware on this computer. Commands arrive on standard input, one per line;
// everything it does leaves on standard output as one JSON object per line.
#include <iostream>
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
                          sim_json(sim_box.face) + ",\"message\":" + sim_json(sim_box.message) + ",\"notification\":" +
                          sim_json(sim_box.notification) + ",\"light\":[" + light + "]" +
                          number("backlight", sim_box.backlight) + number("heard", sim_box.heard) +
                          number("played", sim_box.played) + number("peak", sim_box.peak) +
                          number("refused", sim_box.refused) + flag("microphone", sim_box.microphone_on) +
                          flag("speaker", sim_box.speaker_on) + flag("panel", sim_box.panel_on));
    sim_box.peak = 0;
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
        } else if (command == "double") {
            sim_button(BUTTON_DOUBLE_CLICK);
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
