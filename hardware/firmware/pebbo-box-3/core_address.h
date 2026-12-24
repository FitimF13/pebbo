// The only kind of server a Pebbo body may talk to: the core, by its numeric address at home.
#pragma once

#include <optional>
#include <string>
#include <string_view>

struct CoreAddress {
    std::string host;  // dotted IPv4 address, so no name server is ever asked
    int port = 80;
};

// Reads "http://<address>[:port]/xiaozhi/ota/". Empty for everything else: a name, a public
// address, https, a login in front of the address, another path or anything after it.
std::optional<CoreAddress> ParseCoreAddress(std::string_view url);
