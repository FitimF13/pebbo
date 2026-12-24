// The only kind of server a Pebbo body may talk to: the core, by its numeric address at home.
#pragma once

#include <optional>
#include <string>
#include <string_view>

struct CoreAddress {
    std::string host;  // dotted IPv4 address, so no name server is ever asked
    int port = 80;

    bool operator==(const CoreAddress&) const = default;
};

// Reads "http://<address>[:port]/xiaozhi/ota/". Empty for everything else: a name, a public
// address, https, a login in front of the address, another path or anything after it.
std::optional<CoreAddress> ParseCoreAddress(std::string_view url);

// The same for the address of the conversation, "ws://<address>[:port]/xiaozhi/v1/".
std::optional<CoreAddress> ParseCoreSocket(std::string_view url);
