#include "core_address.h"

#include <array>
#include <charconv>

namespace {

// A decimal number up to `limit` with nothing around it and no leading zero, which some
// parsers would read as octal.
std::optional<int> Number(std::string_view text, int limit) {
    int value = 0;
    auto [end, error] = std::from_chars(text.data(), text.data() + text.size(), value);
    if (text.empty() || text.size() > 5 || error != std::errc() ||
        end != text.data() + text.size() || text[0] == '-' || (text[0] == '0' && text.size() > 1) ||
        value > limit) {
        return std::nullopt;
    }
    return value;
}

// 10.0.0.0/8, 172.16.0.0/12 and 192.168.0.0/16, and the body itself for tests.
bool IsHomeAddress(std::string_view host) {
    std::array<int, 4> parts{};
    for (size_t i = 0; i < parts.size(); i++) {
        size_t end = i + 1 < parts.size() ? host.find('.') : host.size();
        if (end == std::string_view::npos) {
            return false;
        }
        auto part = Number(host.substr(0, end), 255);
        if (!part) {
            return false;
        }
        parts[i] = *part;
        host.remove_prefix(i + 1 < parts.size() ? end + 1 : end);
    }
    return parts[0] == 10 || parts[0] == 127 || (parts[0] == 172 && (parts[1] & 0xF0) == 16) ||
           (parts[0] == 192 && parts[1] == 168);
}

std::optional<CoreAddress> Parse(std::string_view url, std::string_view scheme,
                                 std::string_view path) {
    if (!url.starts_with(scheme) || !url.ends_with(path) ||
        url.size() <= scheme.size() + path.size()) {
        return std::nullopt;
    }
    auto authority = url.substr(scheme.size(), url.size() - scheme.size() - path.size());
    CoreAddress address;
    if (auto colon = authority.find(':'); colon != std::string_view::npos) {
        auto port = Number(authority.substr(colon + 1), 65535);
        if (!port || *port == 0) {
            return std::nullopt;
        }
        address.port = *port;
        authority = authority.substr(0, colon);
    }
    if (!IsHomeAddress(authority)) {
        return std::nullopt;
    }
    address.host = authority;
    return address;
}

}  // namespace

std::optional<CoreAddress> ParseCoreAddress(std::string_view url) {
    return Parse(url, "http://", "/xiaozhi/ota/");
}

std::optional<CoreAddress> ParseCoreSocket(std::string_view url) {
    return Parse(url, "ws://", "/xiaozhi/v1/");
}
