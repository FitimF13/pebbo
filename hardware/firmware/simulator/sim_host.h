// What the simulator needs from the operating system: loopback sockets and one library.
#pragma once

#include <cstddef>

// Connects to 127.0.0.0/8 only. Returns a handle, or -1.
long long sim_connect(const char* host, int port);
int sim_send(long long socket, const char* data, size_t size);
int sim_receive(long long socket, char* data, size_t size);
void sim_shutdown(long long socket);
void sim_close(long long socket);

bool sim_load_library(const char* path);
void* sim_library_function(const char* name);
