// Runs Pebbo's network guard (core_only_network.cc) without a body. Reads one command per line
// and answers each with one line. core/tests/test_firmware_build.py builds and drives it.
#include "core_only_network.h"

#include <sstream>
#include <vector>

int main() {
    CoreOnlyNetwork network;
    std::string line;
    while (std::getline(std::cin, line)) {
        std::istringstream words(line);
        std::string command, a, b, c;
        words >> command >> a >> b >> c;
        bool ok = true;
        if (command == "save") {
            flash[a][b] = c;
        } else if (command == "start") {
            CoreOnlyNetwork::ForgetOtherServers();
        } else if (command == "saved") {
            std::cout << "[" << flash[a][b] << "]\n";
            continue;
        } else if (command == "core") {
            std::cout << CoreOnlyNetwork::CoreUrl() << "\n";
            continue;
        } else if (command == "http") {
            ok = network.CreateHttp(0)->Open(a, b).has_value();
        } else if (command == "websocket") {
            ok = network.CreateWebSocket(1)->Connect(a.c_str()).has_value();
        } else if (command == "tcp") {
            ok = network.CreateTcp(0)->Connect(a, std::stoi(b)).has_value();
        } else if (command == "tls") {
            ok = network.CreateSsl(0)->Connect(a, std::stoi(b)).has_value();
        } else if (command == "udp") {
            ok = network.CreateUdp(0)->Connect(a, std::stoi(b)).has_value();
        } else if (command == "mqtt") {
            ok = network.CreateMqtt(0)->Connect(a, std::stoi(b), "", "", "").has_value();
        } else {
            return 1;
        }
        if (!ok) {
            std::cout << "refused\n";
        } else if (command == "save" || command == "start") {
            std::cout << "done\n";
        }
    }
}
