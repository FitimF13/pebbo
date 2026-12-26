// Runs Pebbo's network guard (core_only_network.cc) without a body. Reads one command per line
// and answers each with one line. core/tests/test_firmware_build.py builds and drives it.
#include "core_address.h"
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
        } else if (command == "settings" || command == "activate") {
            // "settings code TEXT": asks for the settings, and the core answers with this pairing
            // header and text. Prints what the body sent along and what the firmware gets to read.
            HttpClient::sent.clear();
            HttpClient::pairing_answer = a == "-" ? "" : a;
            HttpClient::settings_answer = b;
            auto http = network.CreateHttp(0);
            auto url = CoreOnlyNetwork::CoreUrl() + (command == "activate" ? "activate" : "");
            if (http->Open("POST", url)) {
                std::cout << "secret " << HttpClient::sent["Pairing-Secret"] << "\n"
                          << "token [" << HttpClient::sent["Authorization"] << "]\n"
                          << "reads " << http->ReadAll() << "\n";
                continue;
            }
            ok = false;
        } else if (command == "websocket") {
            ok = network.CreateWebSocket(1)->Connect(a.c_str()).has_value();
        } else if (command == "tcp") {
            ok = network.CreateTcp(0)->Connect(a, std::stoi(b)).has_value();
        } else if (command == "ask") {
            // "ask GET 403": a request over a connection to the core, and its answer in pieces.
            auto tcp = network.CreateTcp(1);
            std::string received;
            tcp->OnStream([&received](const std::string& data) { received += data; });
            auto core = *ParseCoreAddress(CoreOnlyNetwork::CoreUrl());
            tcp->Connect(core.host, core.port);
            std::string text = b == "nothing" ? "" : "HTTP/1.1 " + b + " Synthetic\r\n\r\nHTTP/1.1 403";
            for (size_t i = 0; i < text.size(); i += 5) {
                answer.push_back(text.substr(i, 5));
            }
            tcp->Send(a + " /xiaozhi/v1/ HTTP/1.1\r\n\r\n");
            std::cout << (received == text ? "refusals " : "changed ") << CoreOnlyNetwork::Refusals() << "\n";
            continue;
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
