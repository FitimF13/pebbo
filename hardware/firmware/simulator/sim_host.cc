#include "sim_host.h"

#include <cstring>

#ifdef _WIN32
#include <winsock2.h>
#include <ws2tcpip.h>
#include <mstcpip.h>
#include <windows.h>
#else
#include <arpa/inet.h>
#include <dlfcn.h>
#include <netinet/tcp.h>
#include <sys/socket.h>
#include <unistd.h>
#endif

long long sim_connect(const char* host, int port) {
#ifdef _WIN32
    static const bool started = [] {
        WSADATA data;
        return WSAStartup(MAKEWORD(2, 2), &data) == 0;
    }();
    if (!started) {
        return -1;
    }
#endif
    sockaddr_in address = {};
    address.sin_family = AF_INET;
    address.sin_port = htons(static_cast<unsigned short>(port));
    if (inet_pton(AF_INET, host, &address.sin_addr) != 1 || (ntohl(address.sin_addr.s_addr) >> 24) != 127) {
        return -1;  // The simulator never leaves this computer.
    }
    auto handle = socket(AF_INET, SOCK_STREAM, 0);
    if (static_cast<long long>(handle) < 0) {
        return -1;
    }
#ifdef _WIN32
    // Windows otherwise asks a closed port three times, which takes two seconds.
    TCP_INITIAL_RTO_PARAMETERS once = {TCP_INITIAL_RTO_UNSPECIFIED_RTT, TCP_INITIAL_RTO_NO_SYN_RETRANSMISSIONS};
    DWORD unused = 0;
    WSAIoctl(handle, SIO_TCP_INITIAL_RTO, &once, sizeof(once), nullptr, 0, &unused, nullptr, nullptr);
#endif
    int on = 1;
    setsockopt(handle, IPPROTO_TCP, TCP_NODELAY, reinterpret_cast<const char*>(&on), sizeof(on));
    if (connect(handle, reinterpret_cast<const sockaddr*>(&address), sizeof(address)) != 0) {
        sim_close(static_cast<long long>(handle));
        return -1;
    }
    return static_cast<long long>(handle);
}

int sim_send(long long socket, const char* data, size_t size) {
#ifdef MSG_NOSIGNAL
    return static_cast<int>(send(socket, data, size, MSG_NOSIGNAL));
#else
    return static_cast<int>(send(socket, data, static_cast<int>(size), 0));
#endif
}

int sim_receive(long long socket, char* data, size_t size) {
    return static_cast<int>(recv(socket, data, static_cast<int>(size), 0));
}

void sim_shutdown(long long socket) {
    shutdown(socket, 2);
}

void sim_close(long long socket) {
#ifdef _WIN32
    closesocket(socket);
#else
    close(static_cast<int>(socket));
#endif
}

#ifdef _WIN32
static HMODULE library = nullptr;
bool sim_load_library(const char* path) {
    library = LoadLibraryExA(path, nullptr, LOAD_WITH_ALTERED_SEARCH_PATH);
    return library != nullptr;
}
void* sim_library_function(const char* name) {
    return reinterpret_cast<void*>(GetProcAddress(library, name));
}
#else
static void* library = nullptr;
bool sim_load_library(const char* path) {
    library = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    return library != nullptr;
}
void* sim_library_function(const char* name) { return dlsym(library, name); }
#endif
