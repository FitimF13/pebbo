// Fakes for ESP-IDF and for the hardware of the BOX-3. Threads stand in for FreeRTOS tasks,
// a file for the flash, loopback sockets for Wi-Fi. Waiting is shortened by --speed.
#include "sim_idf.h"

#include <algorithm>
#include <charconv>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <cstdarg>
#include <deque>
#include <fstream>
#include <map>
#include <random>
#include <thread>

#include "assets.h"
#include "sim_box.h"
#include "sim_codec.h"
#include "sim_host.h"
#include "system_info.h"

#include <esp_network.h>
#include <http_client.h>

using Clock = std::chrono::steady_clock;

SimOptions sim_options;
SimBox sim_box;

static Clock::duration faster(double microseconds) {
    return std::chrono::duration_cast<Clock::duration>(
        std::chrono::duration<double, std::micro>(microseconds / sim_options.speed));
}

// -- output -------------------------------------------------------------------------------

std::string sim_json(const std::string& text) {
    std::string out = "\"";
    for (unsigned char c : text) {
        if (c == '"' || c == '\\') {
            out += '\\';
            out += static_cast<char>(c);
        } else if (c < 0x20) {
            char code[8];
            snprintf(code, sizeof(code), "\\u%04x", c);
            out += code;
        } else {
            out += static_cast<char>(c);
        }
    }
    return out + "\"";
}

static std::mutex output_mutex;

void sim_event(const std::string& name, const std::string& fields) {
    std::lock_guard lock(output_mutex);
    printf("{\"event\":%s%s%s}\n", sim_json(name).c_str(), fields.empty() ? "" : ",", fields.c_str());
    fflush(stdout);
}

void sim_exit(int code) {
    fflush(stdout);
    _Exit(code);
}

void sim_log(char level, const char* tag, const char* format, ...) {
    char text[2048];
    va_list arguments;
    va_start(arguments, format);
    vsnprintf(text, sizeof(text), format, arguments);
    va_end(arguments);
    sim_event("log", "\"level\":\"" + std::string(1, level) + "\",\"tag\":" + sim_json(tag) + ",\"text\":" +
                         sim_json(text));
}

const char* esp_err_to_name(esp_err_t error) { return error == ESP_OK ? "ESP_OK" : "ESP_FAIL"; }

void esp_system_abort(const char* reason) {
    sim_event("panic", "\"reason\":" + sim_json(reason));
    sim_exit(43);
}

void esp_restart() {
    sim_before_restart();
    sim_event("restart");
    sim_exit(42);
}

const char* sim_core_url() { return sim_options.core_url.c_str(); }

// -- clock --------------------------------------------------------------------------------

static const auto started = Clock::now();
static std::mutex clock_mutex;
static double clock_offset = 0;  // A body without a battery wakes up in 1970.

static double uptime() { return std::chrono::duration<double>(Clock::now() - started).count(); }

int sim_settimeofday(const struct timeval* now, const void*) {
    std::lock_guard lock(clock_mutex);
    clock_offset = static_cast<double>(now->tv_sec) + now->tv_usec / 1e6 - uptime();
    return 0;
}

int sim_gettimeofday(struct timeval* now, void*) {
    std::lock_guard lock(clock_mutex);
    double seconds = clock_offset + uptime();
    now->tv_sec = static_cast<decltype(now->tv_sec)>(seconds);
    now->tv_usec = static_cast<decltype(now->tv_usec)>((seconds - std::floor(seconds)) * 1e6);
    return 0;
}

int64_t esp_timer_get_time() { return static_cast<int64_t>(uptime() * sim_options.speed * 1e6); }

// -- FreeRTOS -----------------------------------------------------------------------------

struct SimTask {
    std::string name;
};

BaseType_t xTaskCreatePinnedToCore(void (*task)(void*), const char* name, uint32_t, void* argument, UBaseType_t,
                                   TaskHandle_t* handle, int) {
    auto* created = new SimTask{name};
    if (handle != nullptr) {
        *handle = created;
    }
    std::thread(task, argument).detach();
    return pdPASS;
}

BaseType_t xTaskCreate(void (*task)(void*), const char* name, uint32_t stack, void* argument, UBaseType_t priority,
                       TaskHandle_t* handle) {
    return xTaskCreatePinnedToCore(task, name, stack, argument, priority, handle, 0);
}

TaskHandle_t xTaskCreateStatic(void (*task)(void*), const char* name, uint32_t stack, void* argument,
                               UBaseType_t priority, StackType_t*, StaticTask_t*) {
    TaskHandle_t handle = nullptr;
    xTaskCreate(task, name, stack, argument, priority, &handle);
    return handle;
}

void vTaskDelete(TaskHandle_t task) {
    // Tasks end themselves in their last line; their thread ends right after it.
    if (task != nullptr) {
        esp_system_abort("vTaskDelete of another task");
    }
}
void vTaskDelay(TickType_t ticks) { std::this_thread::sleep_for(faster(ticks * 1000.0)); }
void vTaskPrioritySet(TaskHandle_t, UBaseType_t) {}
UBaseType_t uxTaskPriorityGet(TaskHandle_t) { return 10; }
TickType_t xTaskGetTickCount() { return static_cast<TickType_t>(esp_timer_get_time() / 1000); }

struct SimEventGroup {
    std::mutex mutex;
    std::condition_variable changed;
    EventBits_t bits = 0;
};

EventGroupHandle_t xEventGroupCreate() { return new SimEventGroup; }
void vEventGroupDelete(EventGroupHandle_t group) { delete group; }

EventBits_t xEventGroupSetBits(EventGroupHandle_t group, EventBits_t bits) {
    // Notifies under the lock: the waiting task may delete the group as soon as it wakes.
    std::lock_guard lock(group->mutex);
    group->bits |= bits;
    group->changed.notify_all();
    return group->bits;
}

EventBits_t xEventGroupClearBits(EventGroupHandle_t group, EventBits_t bits) {
    std::lock_guard lock(group->mutex);
    auto before = group->bits;
    group->bits &= ~bits;
    return before;
}

EventBits_t xEventGroupGetBits(EventGroupHandle_t group) {
    std::lock_guard lock(group->mutex);
    return group->bits;
}

EventBits_t xEventGroupWaitBits(EventGroupHandle_t group, EventBits_t bits, BaseType_t clear, BaseType_t all,
                                TickType_t ticks) {
    std::unique_lock lock(group->mutex);
    auto ready = [&] { return all ? (group->bits & bits) == bits : (group->bits & bits) != 0; };
    if (ticks == portMAX_DELAY) {
        group->changed.wait(lock, ready);
    } else {
        // In real time: what is waited for here is the network and other threads.
        group->changed.wait_for(lock, std::chrono::milliseconds(ticks), ready);
    }
    auto result = group->bits;
    if (clear && ready()) {
        group->bits &= ~bits;
    }
    return result;
}

// -- timers -------------------------------------------------------------------------------

struct SimTimer {
    esp_timer_create_args_t args;
    bool active = false;
    bool periodic = false;
    Clock::duration period{};
    Clock::time_point due;
};

struct TimerTask {
    std::mutex mutex;
    std::condition_variable changed;
    std::vector<SimTimer*> timers;
    std::deque<std::function<void()>> functions;

    void Run() {
        std::unique_lock lock(mutex);
        while (true) {
            if (!functions.empty()) {
                auto function = std::move(functions.front());
                functions.pop_front();
                lock.unlock();
                function();
                lock.lock();
                continue;
            }
            SimTimer* next = nullptr;
            for (auto* timer : timers) {
                if (timer->active && (next == nullptr || timer->due < next->due)) {
                    next = timer;
                }
            }
            auto now = Clock::now();
            if (next == nullptr) {
                changed.wait(lock);
                continue;
            }
            if (next->due > now) {
                changed.wait_until(lock, next->due);
                continue;
            }
            if (next->periodic) {
                next->due = next->args.skip_unhandled_events ? now + next->period : next->due + next->period;
            } else {
                next->active = false;
            }
            auto args = next->args;
            lock.unlock();
            if (std::string_view(args.name) == "pebbo_pulse") {
                sim_pulse([args] { args.callback(args.arg); });
            } else {
                args.callback(args.arg);
            }
            lock.lock();
        }
    }
};
static TimerTask& timer_task = *new TimerTask;

static void ensure_timer_task() {
    static const bool running = [] {
        std::thread([] { timer_task.Run(); }).detach();
        return true;
    }();
    (void)running;
}

void sim_in_timer_task(std::function<void()> function) {
    ensure_timer_task();
    std::lock_guard lock(timer_task.mutex);
    timer_task.functions.push_back(std::move(function));
    timer_task.changed.notify_all();
}

esp_err_t esp_timer_create(const esp_timer_create_args_t* args, esp_timer_handle_t* timer) {
    ensure_timer_task();
    std::lock_guard lock(timer_task.mutex);
    *timer = new SimTimer{*args};
    timer_task.timers.push_back(*timer);
    return ESP_OK;
}

static esp_err_t start_timer(esp_timer_handle_t timer, uint64_t microseconds, bool periodic) {
    std::lock_guard lock(timer_task.mutex);
    if (timer->active) {
        return ESP_ERR_INVALID_STATE;
    }
    timer->active = true;
    timer->periodic = periodic;
    timer->period = faster(static_cast<double>(microseconds));
    timer->due = Clock::now() + timer->period;
    timer_task.changed.notify_all();
    return ESP_OK;
}

esp_err_t esp_timer_start_once(esp_timer_handle_t timer, uint64_t microseconds) {
    return start_timer(timer, microseconds, false);
}
esp_err_t esp_timer_start_periodic(esp_timer_handle_t timer, uint64_t microseconds) {
    return start_timer(timer, microseconds, true);
}
esp_err_t esp_timer_stop(esp_timer_handle_t timer) {
    std::lock_guard lock(timer_task.mutex);
    bool active = timer->active;
    timer->active = false;
    return active ? ESP_OK : ESP_ERR_INVALID_STATE;
}
esp_err_t esp_timer_delete(esp_timer_handle_t timer) {
    std::lock_guard lock(timer_task.mutex);
    std::erase(timer_task.timers, timer);
    delete timer;
    return ESP_OK;
}

// -- system -------------------------------------------------------------------------------

esp_reset_reason_t esp_reset_reason() { return sim_options.restarted ? ESP_RST_SW : ESP_RST_POWERON; }

void esp_fill_random(void* buffer, size_t size) {
    std::random_device random;
    for (size_t i = 0; i < size; i++) {
        static_cast<uint8_t*>(buffer)[i] = static_cast<uint8_t>(random());
    }
}

// Locally administered addresses that no device carries.
esp_err_t esp_read_mac(uint8_t* mac, esp_mac_type_t) {
    const uint8_t address[6] = {2, 0, 0, 0, 0, static_cast<uint8_t>(sim_options.number)};
    memcpy(mac, address, sizeof(address));
    return ESP_OK;
}

void esp_chip_info(esp_chip_info_t* info) { *info = {9, 0x12, 2, 2}; }

esp_pthread_cfg_t esp_pthread_get_default_config() { return {}; }
esp_err_t esp_pthread_set_cfg(const esp_pthread_cfg_t*) { return ESP_OK; }

void* heap_caps_malloc(size_t size, uint32_t) { return malloc(size); }
void heap_caps_free(void* memory) { free(memory); }
size_t heap_caps_get_free_size(uint32_t) { return 100000; }
size_t heap_caps_get_minimum_free_size(uint32_t) { return 100000; }
size_t heap_caps_get_largest_free_block(uint32_t) { return 100000; }
size_t heap_caps_get_total_size(uint32_t) { return 100000; }

size_t SystemInfo::GetFlashSize() { return 16 * 1024 * 1024; }
size_t SystemInfo::GetMinimumFreeHeapSize() { return 100000; }
size_t SystemInfo::GetFreeHeapSize() { return 100000; }
std::string SystemInfo::GetMacAddress() {
    char text[18];
    snprintf(text, sizeof(text), "02:00:00:00:00:%02x", sim_options.number & 0xff);
    return text;
}
std::string SystemInfo::GetChipModelName() { return "esp32s3"; }
std::string SystemInfo::GetUserAgent() { return std::string(BOARD_NAME) + "/simulator"; }
esp_err_t SystemInfo::PrintTaskCpuUsage(TickType_t) { return ESP_OK; }
void SystemInfo::PrintTaskList() {}
void SystemInfo::PrintHeapStats() {}
void SystemInfo::PrintPmLocks() {}

static const esp_partition_t PARTITION = {0, 0x10, 0x20000, 0x3f0000, 0x1000, "ota_0"};
esp_partition_iterator_t esp_partition_find(int, int, const char*) {
    return reinterpret_cast<esp_partition_iterator_t>(1);
}
const esp_partition_t* esp_partition_get(esp_partition_iterator_t) { return &PARTITION; }
esp_partition_iterator_t esp_partition_next(esp_partition_iterator_t) { return nullptr; }
void esp_partition_iterator_release(esp_partition_iterator_t) {}

const esp_app_desc_t* esp_app_get_description() {
    static const esp_app_desc_t description = {"0.0.0", "xiaozhi", "00:00:00", "Jan 1 2000", "simulator", {}};
    return &description;
}
const esp_partition_t* esp_ota_get_running_partition() { return &PARTITION; }
esp_err_t esp_ota_get_state_partition(const esp_partition_t*, esp_ota_img_states_t* state) {
    *state = ESP_OTA_IMG_VALID;
    return ESP_OK;
}
esp_err_t esp_ota_mark_app_valid_cancel_rollback() { return ESP_OK; }

// Nothing may ever get as far as writing a firmware.
const esp_partition_t* esp_ota_get_next_update_partition(const esp_partition_t*) { return &PARTITION; }
static esp_err_t update(const char* step) {
    sim_event("update", "\"step\":" + sim_json(step));
    return ESP_FAIL;
}
esp_err_t esp_ota_begin(const esp_partition_t*, size_t, esp_ota_handle_t*) { return update("begin"); }
esp_err_t esp_ota_write(esp_ota_handle_t, const void*, size_t) { return update("write"); }
esp_err_t esp_ota_end(esp_ota_handle_t) { return update("end"); }
esp_err_t esp_ota_abort(esp_ota_handle_t) { return update("abort"); }
esp_err_t esp_ota_set_boot_partition(const esp_partition_t*) { return update("boot"); }

// The faces are checked by the build; here only their names matter.
Assets::Assets() {}
Assets::~Assets() {}
bool Assets::Download(std::string, std::function<void(int, size_t)>) { return update("faces") == ESP_OK; }
bool Assets::Apply(bool) { return true; }
bool Assets::GetAssetData(const std::string&, void*&, size_t&) { return false; }

// -- flash --------------------------------------------------------------------------------

// One line per setting: namespace, key, type and value, separated by tabs.
struct Flash {
    using Value = std::pair<char, std::string>;
    std::mutex mutex;
    std::map<std::string, std::map<std::string, Value>> spaces;
    std::map<nvs_handle_t, std::pair<std::string, bool>> handles;
    nvs_handle_t last = 0;

    Flash() {
        std::ifstream file(sim_options.flash);
        std::string space, key, type, value;
        while (std::getline(file, space, '\t') && std::getline(file, key, '\t') && std::getline(file, type, '\t') &&
               std::getline(file, value)) {
            spaces[space][key] = {type[0], value};
        }
    }
    void Save() {
        std::ofstream file(sim_options.flash, std::ios::binary | std::ios::trunc);
        for (auto& [space, values] : spaces) {
            for (auto& [key, value] : values) {
                file << space << '\t' << key << '\t' << value.first << '\t' << value.second << '\n';
            }
        }
    }
    esp_err_t Get(nvs_handle_t handle, const char* key, char type, std::string& value) {
        std::lock_guard lock(mutex);
        auto& values = spaces[handles.at(handle).first];
        auto found = values.find(key);
        if (found == values.end() || found->second.first != type) {
            return ESP_ERR_NVS_NOT_FOUND;
        }
        value = found->second.second;
        return ESP_OK;
    }
    esp_err_t Set(nvs_handle_t handle, const char* key, char type, const std::string& value) {
        std::lock_guard lock(mutex);
        auto& [space, writable] = handles.at(handle);
        // The flash keeps keys of at most 15 characters.
        if (!writable || strlen(key) > 15 || value.find_first_of("\t\r\n") != std::string::npos) {
            return ESP_ERR_INVALID_ARG;
        }
        spaces[space][key] = {type, value};
        return ESP_OK;
    }
};
static Flash& flash() {
    static auto* instance = new Flash;
    return *instance;
}

esp_err_t nvs_open(const char* space, nvs_open_mode_t mode, nvs_handle_t* handle) {
    auto& nvs = flash();
    std::lock_guard lock(nvs.mutex);
    if (strlen(space) > 15) {
        return ESP_ERR_INVALID_ARG;
    }
    if (mode == NVS_READONLY && !nvs.spaces.contains(space)) {
        return ESP_ERR_NVS_NOT_FOUND;
    }
    nvs.spaces[space];
    *handle = ++nvs.last;
    nvs.handles[*handle] = {space, mode == NVS_READWRITE};
    return ESP_OK;
}
void nvs_close(nvs_handle_t handle) {
    std::lock_guard lock(flash().mutex);
    flash().handles.erase(handle);
}
esp_err_t nvs_commit(nvs_handle_t) {
    std::lock_guard lock(flash().mutex);
    flash().Save();
    return ESP_OK;
}
esp_err_t nvs_get_str(nvs_handle_t handle, const char* key, char* out, size_t* length) {
    std::string value;
    if (auto error = flash().Get(handle, key, 's', value); error != ESP_OK) {
        return error;
    }
    if (out != nullptr) {
        if (*length < value.size() + 1) {
            return ESP_ERR_INVALID_ARG;
        }
        memcpy(out, value.c_str(), value.size() + 1);
    }
    *length = value.size() + 1;
    return ESP_OK;
}
esp_err_t nvs_set_str(nvs_handle_t handle, const char* key, const char* value) {
    return flash().Set(handle, key, 's', value);
}
esp_err_t nvs_get_i32(nvs_handle_t handle, const char* key, int32_t* out) {
    std::string value;
    auto error = flash().Get(handle, key, 'i', value);
    if (error == ESP_OK) {
        *out = std::stoi(value);
    }
    return error;
}
esp_err_t nvs_set_i32(nvs_handle_t handle, const char* key, int32_t value) {
    return flash().Set(handle, key, 'i', std::to_string(value));
}
esp_err_t nvs_get_u8(nvs_handle_t handle, const char* key, uint8_t* out) {
    std::string value;
    auto error = flash().Get(handle, key, 'b', value);
    if (error == ESP_OK) {
        *out = static_cast<uint8_t>(std::stoi(value));
    }
    return error;
}
esp_err_t nvs_set_u8(nvs_handle_t handle, const char* key, uint8_t value) {
    return flash().Set(handle, key, 'b', std::to_string(value));
}
esp_err_t nvs_erase_key(nvs_handle_t handle, const char* key) {
    std::lock_guard lock(flash().mutex);
    return flash().spaces[flash().handles.at(handle).first].erase(key) ? ESP_OK : ESP_ERR_NVS_NOT_FOUND;
}
esp_err_t nvs_erase_all(nvs_handle_t handle) {
    std::lock_guard lock(flash().mutex);
    flash().spaces[flash().handles.at(handle).first].clear();
    return ESP_OK;
}

// -- display, light, button ---------------------------------------------------------------

struct SimPanel {};
static SimPanel panel_instance;

esp_err_t spi_bus_initialize(spi_host_device_t, const spi_bus_config_t*, int) { return ESP_OK; }
esp_err_t esp_lcd_new_panel_io_spi(spi_host_device_t, const esp_lcd_panel_io_spi_config_t*,
                                   esp_lcd_panel_io_handle_t* io) {
    *io = &panel_instance;
    return ESP_OK;
}
esp_err_t esp_lcd_new_panel_ili9341(esp_lcd_panel_io_handle_t, const esp_lcd_panel_dev_config_t*,
                                    esp_lcd_panel_handle_t* panel) {
    *panel = &panel_instance;
    return ESP_OK;
}
esp_err_t esp_lcd_panel_reset(esp_lcd_panel_handle_t) { return ESP_OK; }
esp_err_t esp_lcd_panel_init(esp_lcd_panel_handle_t) { return ESP_OK; }
esp_err_t esp_lcd_panel_invert_color(esp_lcd_panel_handle_t, bool) { return ESP_OK; }
esp_err_t esp_lcd_panel_swap_xy(esp_lcd_panel_handle_t, bool) { return ESP_OK; }
esp_err_t esp_lcd_panel_mirror(esp_lcd_panel_handle_t, bool, bool) { return ESP_OK; }
esp_err_t esp_lcd_panel_disp_on_off(esp_lcd_panel_handle_t, bool on) {
    std::lock_guard lock(sim_box.mutex);
    sim_box.panel_on = on;
    return ESP_OK;
}

static uint32_t next_duty = 0;
esp_err_t ledc_timer_config(const ledc_timer_config_t*) { return ESP_OK; }
esp_err_t ledc_channel_config(const ledc_channel_config_t*) { return ESP_OK; }
esp_err_t ledc_set_duty(int, int, uint32_t duty) {
    next_duty = duty;
    return ESP_OK;
}
esp_err_t ledc_update_duty(int, int) {
    std::lock_guard lock(sim_box.mutex);
    sim_box.backlight = static_cast<int>(next_duty);
    return ESP_OK;
}
esp_err_t ledc_stop(int, int, uint32_t) { return ESP_OK; }

struct SimStrip {
    std::vector<uint32_t> pixels;
};
esp_err_t led_strip_new_rmt_device(const led_strip_config_t* config, const led_strip_rmt_config_t*,
                                   led_strip_handle_t* strip) {
    *strip = new SimStrip{std::vector<uint32_t>(config->max_leds)};
    return ESP_OK;
}
esp_err_t led_strip_set_pixel(led_strip_handle_t strip, uint32_t index, uint32_t red, uint32_t green, uint32_t blue) {
    if (index >= strip->pixels.size() || red > 255 || green > 255 || blue > 255) {
        esp_system_abort("led_strip_set_pixel out of range");
    }
    strip->pixels[index] = red << 16 | green << 8 | blue;
    return ESP_OK;
}
esp_err_t led_strip_refresh(led_strip_handle_t strip) {
    std::lock_guard lock(sim_box.mutex);
    sim_box.light = strip->pixels;
    return ESP_OK;
}
esp_err_t led_strip_clear(led_strip_handle_t strip) {
    std::fill(strip->pixels.begin(), strip->pixels.end(), 0);
    return led_strip_refresh(strip);
}
esp_err_t led_strip_del(led_strip_handle_t strip) {
    delete strip;
    return ESP_OK;
}

struct SimButton {
    std::map<int, std::pair<void (*)(void*, void*), void*>> callbacks;
};
static SimButton* boot_button = nullptr;

esp_err_t iot_button_new_gpio_device(const button_config_t*, const button_gpio_config_t* gpio, button_handle_t* button) {
    *button = new SimButton;
    if (gpio->gpio_num == GPIO_NUM_0) {
        boot_button = *button;
    }
    return ESP_OK;
}
esp_err_t iot_button_register_cb(button_handle_t button, button_event_t event, button_event_args_t*,
                                 void (*callback)(void*, void*), void* data) {
    button->callbacks[event] = {callback, data};
    return ESP_OK;
}
esp_err_t iot_button_delete(button_handle_t button) {
    delete button;
    return ESP_OK;
}
void sim_press(int event) {
    if (boot_button != nullptr && boot_button->callbacks.contains(event)) {
        auto [callback, data] = boot_button->callbacks[event];
        callback(boot_button, data);
    }
}
void sim_button(int event) {
    sim_in_timer_task([event] {
        sim_press(event);
        sim_event("pressed");
    });
}

struct SimBus {
    uint16_t address = 0;
};
esp_err_t i2c_new_master_bus(const i2c_master_bus_config_t*, i2c_master_bus_handle_t* bus) {
    *bus = new SimBus;
    return ESP_OK;
}

// The touch panel: a status register that holds the news until 0 is written to it. A tap is
// a finger that comes and goes.
static constexpr uint16_t TOUCH_ADDRESS = 0x5D;
static bool touch_read = false, finger_down = false;

esp_err_t i2c_master_probe(i2c_master_bus_handle_t, uint16_t address, int) {
    return address == TOUCH_ADDRESS && sim_options.touch_panel ? ESP_OK : ESP_ERR_NOT_FOUND;
}
esp_err_t i2c_master_bus_add_device(i2c_master_bus_handle_t, const i2c_device_config_t* config,
                                    i2c_master_dev_handle_t* device) {
    *device = new SimBus{config->device_address};
    return ESP_OK;
}
esp_err_t i2c_master_transmit_receive(i2c_master_dev_handle_t device, const uint8_t* data, size_t size, uint8_t* answer,
                                      size_t answer_size, int) {
    std::lock_guard lock(sim_box.mutex);
    if (device->address != TOUCH_ADDRESS || size != 2 || data[0] != 0x81 || data[1] != 0x4E || answer_size != 1) {
        return ESP_FAIL;
    }
    *answer = sim_box.touched ? 0x81 : finger_down ? 0x80 : 0;
    touch_read = *answer != 0;
    return ESP_OK;
}
esp_err_t i2c_master_transmit(i2c_master_dev_handle_t, const uint8_t* data, size_t size, int) {
    std::lock_guard lock(sim_box.mutex);
    if (size == 3 && data[2] == 0 && touch_read) {
        finger_down = sim_box.touched;
        sim_box.touched = touch_read = false;
    }
    return ESP_OK;
}

// -- sound --------------------------------------------------------------------------------

// A codec works in real time: it hands out and takes samples no faster than they last.
static void pace(Clock::time_point& until, int samples, int rate) {
    auto now = Clock::now();
    auto length = faster(samples * 1e6 / rate);
    // The hardware buffers about 60 ms.
    until = std::max(until + length, now - faster(60000));
    if (until > now) {
        std::this_thread::sleep_until(until);
    }
}

void BoxAudioCodec::EnableInput(bool enable) {
    AudioCodec::EnableInput(enable);
    std::lock_guard lock(sim_box.mutex);
    sim_box.microphone_on = enable;
}

void BoxAudioCodec::EnableOutput(bool enable) { AudioCodec::EnableOutput(enable); }

int BoxAudioCodec::Read(int16_t* samples, int count) {
    if (!input_enabled_) {
        return count;
    }
    static Clock::time_point until;
    int frames = count / input_channels_;
    pace(until, frames, input_sample_rate_);
    std::lock_guard lock(sim_box.mutex);
    for (int i = 0; i < frames; i++) {
        double tone = sim_box.tone ? 8000 * std::sin(2 * 3.14159265358979 * 440 * phase_++ / input_sample_rate_) : 0;
        for (int channel = 0; channel < input_channels_; channel++) {
            // The second channel is what the speaker plays, for echo cancellation.
            samples[i * input_channels_ + channel] = channel == 0 ? static_cast<int16_t>(tone) : 0;
        }
    }
    sim_box.heard += frames;
    return count;
}

int BoxAudioCodec::Write(const int16_t* samples, int count) {
    if (!output_enabled_) {
        return count;
    }
    static Clock::time_point until;
    pace(until, count, output_sample_rate_);
    std::lock_guard lock(sim_box.mutex);
    sim_box.played += count;
    for (int i = 0; i < count; i++) {
        sim_box.peak = std::max(sim_box.peak, std::abs(static_cast<int>(samples[i])));
    }
    return count;
}

// Espressif's Opus is a library for the chip only. The same frames go through libopus here.
template <typename Function>
static Function* opus(const char* name) {
    auto* function = reinterpret_cast<Function*>(sim_library_function(name));
    if (function == nullptr) {
        esp_system_abort("libopus misses a function");
    }
    return function;
}

struct OpusEncoder {
    void* state;
    int samples;
};
struct OpusDecoder {
    void* state;
    int rate, samples;
};

esp_audio_err_t esp_opus_enc_open(void* config, uint32_t size, void** encoder) {
    auto* settings = static_cast<esp_opus_enc_config_t*>(config);
    int error = 0;
    void* state = opus<void*(int, int, int, int*)>("opus_encoder_create")(settings->sample_rate, settings->channel, 2049, &error);
    if (size != sizeof(*settings) || error != 0) {
        return ESP_AUDIO_ERR_FAIL;
    }
    *encoder = new OpusEncoder{state, settings->sample_rate * settings->frame_duration / 1000};
    return ESP_AUDIO_ERR_OK;
}
esp_audio_err_t esp_opus_enc_get_frame_size(void* encoder, int* in, int* out) {
    *in = static_cast<OpusEncoder*>(encoder)->samples * static_cast<int>(sizeof(int16_t));
    *out = 4000;
    return ESP_AUDIO_ERR_OK;
}
esp_audio_err_t esp_opus_enc_process(void* encoder, esp_audio_enc_in_frame_t* in, esp_audio_enc_out_frame_t* out) {
    auto* opened = static_cast<OpusEncoder*>(encoder);
    if (in->len != opened->samples * sizeof(int16_t)) {
        return ESP_AUDIO_ERR_FAIL;
    }
    int size = opus<int(void*, const int16_t*, int, unsigned char*, int)>("opus_encode")(
        opened->state, reinterpret_cast<int16_t*>(in->buffer), opened->samples, out->buffer, static_cast<int>(out->len));
    out->encoded_bytes = std::max(size, 0);
    return size > 0 ? ESP_AUDIO_ERR_OK : ESP_AUDIO_ERR_FAIL;
}
esp_audio_err_t esp_opus_enc_close(void* encoder) {
    opus<void(void*)>("opus_encoder_destroy")(static_cast<OpusEncoder*>(encoder)->state);
    delete static_cast<OpusEncoder*>(encoder);
    return ESP_AUDIO_ERR_OK;
}

static void* new_decoder(int rate) {
    int error = 0;
    void* state = opus<void*(int, int, int*)>("opus_decoder_create")(rate, 1, &error);
    return error == 0 ? state : nullptr;
}
esp_audio_err_t esp_opus_dec_open(void* config, uint32_t, void** decoder) {
    auto* settings = static_cast<esp_opus_dec_cfg_t*>(config);
    int rate = static_cast<int>(settings->sample_rate);
    auto* state = new_decoder(rate);
    if (state == nullptr) {
        return ESP_AUDIO_ERR_FAIL;
    }
    *decoder = new OpusDecoder{state, rate, rate * settings->frame_duration / 1000};
    return ESP_AUDIO_ERR_OK;
}
esp_audio_err_t esp_opus_dec_decode(void* decoder, esp_audio_dec_in_raw_t* in, esp_audio_dec_out_frame_t* out,
                                    esp_audio_dec_info_t* info) {
    auto* opened = static_cast<OpusDecoder*>(decoder);
    int samples = opus<int(void*, const unsigned char*, int, int16_t*, int, int)>("opus_decode")(
        opened->state, in->buffer, static_cast<int>(in->len), reinterpret_cast<int16_t*>(out->buffer),
        static_cast<int>(out->len / sizeof(int16_t)), 0);
    if (samples < 0) {
        return ESP_AUDIO_ERR_FAIL;
    }
    in->consumed = in->len;
    out->decoded_size = samples * sizeof(int16_t);
    info->sample_rate = opened->rate;
    return ESP_AUDIO_ERR_OK;
}
esp_audio_err_t esp_opus_dec_reset(void* decoder) {
    auto* opened = static_cast<OpusDecoder*>(decoder);
    opus<void(void*)>("opus_decoder_destroy")(opened->state);
    opened->state = new_decoder(opened->rate);
    return ESP_AUDIO_ERR_OK;
}
esp_audio_err_t esp_opus_dec_close(void* decoder) {
    opus<void(void*)>("opus_decoder_destroy")(static_cast<OpusDecoder*>(decoder)->state);
    delete static_cast<OpusDecoder*>(decoder);
    return ESP_AUDIO_ERR_OK;
}

// Takes the nearest sample. Good enough to count samples and to recognise a tone.
struct SimRate {
    esp_ae_rate_cvt_cfg_t config;
    uint64_t in = 0, out = 0;
};
int esp_ae_rate_cvt_open(esp_ae_rate_cvt_cfg_t* config, esp_ae_rate_cvt_handle_t* handle) {
    *handle = new SimRate{*config};
    return 0;
}
int esp_ae_rate_cvt_get_max_out_sample_num(esp_ae_rate_cvt_handle_t handle, uint32_t in, uint32_t* out) {
    *out = static_cast<uint32_t>(static_cast<uint64_t>(in) * handle->config.dest_rate / handle->config.src_rate + 2);
    return 0;
}
int esp_ae_rate_cvt_process(esp_ae_rate_cvt_handle_t handle, esp_ae_sample_t in, uint32_t in_samples,
                            esp_ae_sample_t out, uint32_t* out_samples) {
    auto& config = handle->config;
    auto* from = static_cast<const int16_t*>(in);
    auto* to = static_cast<int16_t*>(out);
    uint32_t written = 0;
    while (written < *out_samples) {
        uint64_t position = handle->out * config.src_rate / config.dest_rate;
        if (position >= handle->in + in_samples) {
            break;
        }
        for (int channel = 0; channel < config.channel; channel++) {
            *to++ = from[(position - handle->in) * config.channel + channel];
        }
        handle->out++;
        written++;
    }
    handle->in += in_samples;
    *out_samples = written;
    return 0;
}
int esp_ae_rate_cvt_reset(esp_ae_rate_cvt_handle_t handle) {
    handle->in = handle->out = 0;
    return 0;
}
void esp_ae_rate_cvt_close(esp_ae_rate_cvt_handle_t handle) { delete handle; }

// No echo cancellation, no wake word: the first microphone goes through, and anything but
// silence counts as a voice.
srmodel_list_t* esp_srmodel_init(const char*) { return nullptr; }
void esp_srmodel_deinit(srmodel_list_t*) {}
char* esp_srmodel_filter(srmodel_list_t*, const char*, const char*) { return nullptr; }
char* esp_srmodel_get_wake_words(srmodel_list_t*, char*) { return nullptr; }
afe_config_t* afe_config_init(const char* format, srmodel_list_t*, int, int) {
    auto* config = new afe_config_t{};
    config->channels = static_cast<int>(strlen(format));
    return config;
}
void afe_config_free(afe_config_t* config) { delete config; }

static constexpr int AFE_SAMPLES = 512;
struct esp_afe_sr_data_t {
    int channels;
    std::mutex mutex;
    std::condition_variable fed;
    std::deque<std::vector<int16_t>> chunks;
    std::vector<int16_t> fetched;
    afe_fetch_result_t result = {};
};
esp_afe_sr_iface_t* esp_afe_handle_from_config(const afe_config_t*) {
    static esp_afe_sr_iface_t iface = {
        .create_from_config = [](afe_config_t* config) { return new esp_afe_sr_data_t{config->channels}; },
        .feed =
            [](esp_afe_sr_data_t* afe, const int16_t* in) {
                std::vector<int16_t> chunk(AFE_SAMPLES);
                for (int i = 0; i < AFE_SAMPLES; i++) {
                    chunk[i] = in[i * afe->channels];
                }
                std::lock_guard lock(afe->mutex);
                afe->chunks.push_back(std::move(chunk));
                afe->fed.notify_all();
                return AFE_SAMPLES;
            },
        .fetch_with_delay =
            [](esp_afe_sr_data_t* afe, TickType_t) {
                std::unique_lock lock(afe->mutex);
                afe->fed.wait(lock, [&] { return !afe->chunks.empty(); });
                afe->fetched = std::move(afe->chunks.front());
                afe->chunks.pop_front();
                bool voice = std::any_of(afe->fetched.begin(), afe->fetched.end(), [](int16_t s) { return s != 0; });
                afe->result = {};
                afe->result.data = afe->fetched.data();
                afe->result.data_size = AFE_SAMPLES * static_cast<int>(sizeof(int16_t));
                afe->result.vad_state = voice ? VAD_SPEECH : VAD_SILENCE;
                return &afe->result;
            },
        .reset_buffer =
            [](esp_afe_sr_data_t* afe) {
                std::lock_guard lock(afe->mutex);
                afe->chunks.clear();
                return 0;
            },
        .get_feed_chunksize = [](esp_afe_sr_data_t*) { return AFE_SAMPLES; },
        .get_fetch_chunksize = [](esp_afe_sr_data_t*) { return AFE_SAMPLES; },
        .enable_wakenet = [](esp_afe_sr_data_t*) { return 0; },
        .disable_wakenet = [](esp_afe_sr_data_t*) { return 0; },
        .enable_aec = [](esp_afe_sr_data_t*) { return 0; },
        .disable_aec = [](esp_afe_sr_data_t*) { return 0; },
        .print_pipeline = [](esp_afe_sr_data_t*) {},
        .destroy = [](esp_afe_sr_data_t* afe) { delete afe; },
    };
    return &iface;
}

// -- network ------------------------------------------------------------------------------

static const char BASE64[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

int mbedtls_base64_encode(unsigned char* out, size_t size, size_t* written, const unsigned char* in, size_t length) {
    size_t needed = (length + 2) / 3 * 4;
    if (size < needed + 1) {
        *written = needed + 1;
        return -0x2A;
    }
    for (size_t i = 0; i < length; i += 3) {
        uint32_t bits = in[i] << 16 | (i + 1 < length ? in[i + 1] << 8 : 0) | (i + 2 < length ? in[i + 2] : 0);
        *out++ = BASE64[bits >> 18];
        *out++ = BASE64[bits >> 12 & 63];
        *out++ = i + 1 < length ? BASE64[bits >> 6 & 63] : '=';
        *out++ = i + 2 < length ? BASE64[bits & 63] : '=';
    }
    *out = 0;
    *written = needed;
    return 0;
}

int mbedtls_base64_decode(unsigned char* out, size_t size, size_t* written, const unsigned char* in, size_t length) {
    std::vector<unsigned char> bytes;
    uint32_t bits = 0;
    int count = 0;
    for (size_t i = 0; i < length && in[i] != '='; i++) {
        const char* found = in[i] == 0 ? nullptr : strchr(BASE64, in[i]);
        if (found == nullptr) {
            return -0x2C;
        }
        bits = bits << 6 | static_cast<uint32_t>(found - BASE64);
        if ((count += 6) >= 8) {
            bytes.push_back(static_cast<unsigned char>(bits >> (count -= 8)));
        }
    }
    *written = bytes.size();
    if (size < bytes.size()) {
        return -0x2A;
    }
    std::copy(bytes.begin(), bytes.end(), out);
    return 0;
}

// The setup page of the firmware checks this address; the guard decides what is reached.
bool wifi_config::IsValidOtaUrl(std::string_view url) {
    return url.empty() || url.starts_with("http://") || url.starts_with("https://");
}

// Other programs on this computer are no more a test's business than other computers: only the
// port of the core is ever opened. Every attempt is reported, so a test sees what it refused.
static bool is_core(const std::string& host, int port) {
    std::string_view url = sim_options.core_url;
    auto start = std::string_view("http://").size();
    auto authority = url.substr(start, url.find('/', start) - start);
    auto colon = authority.find(':');
    int core_port = 80;
    if (colon != std::string_view::npos) {
        std::from_chars(authority.data() + colon + 1, authority.data() + authority.size(), core_port);
    }
    return host == authority.substr(0, colon) && port == core_port;
}

// Same promises as EspTcp of the firmware: one receive task, `connected_` cleared before the
// callback, and one callback per connection whichever side closes it.
class HostTcp : public Tcp {
public:
    ~HostTcp() override { Disconnect(); }

    NetworkResult<> Connect(const std::string& host, int port) override {
        Disconnect();
        bool allowed = is_core(host, port);
        {
            std::lock_guard lock(sim_box.mutex);
            allowed = allowed && sim_box.wifi;
        }
        socket_ = allowed ? sim_connect(host.c_str(), port) : -1;
        sim_event("connect", "\"host\":" + sim_json(host) + ",\"port\":" + std::to_string(port) + ",\"ok\":" +
                                 (socket_ >= 0 ? "true" : "false"));
        if (socket_ < 0) {
            return Fail(NetworkError::NetworkUnavailable());
        }
        connected_ = true;
        {
            std::lock_guard lock(open_mutex_);
            open_.push_back(socket_);
        }
        receiver_ = std::thread([this] { Receive(); });
        return {};
    }

    void Disconnect() override {
        bool was_connected = connected_.exchange(false);
        if (socket_ >= 0) {
            sim_shutdown(socket_);
        }
        if (receiver_.joinable()) {
            if (receiver_.get_id() == std::this_thread::get_id()) {
                esp_system_abort("a connection was closed from its own receive task");
            }
            receiver_.join();
        }
        if (socket_ >= 0) {
            {
                std::lock_guard lock(open_mutex_);
                std::erase(open_, socket_);
            }
            sim_close(socket_);
            socket_ = -1;
        }
        if (was_connected && disconnect_callback_) {
            disconnect_callback_();
        }
    }

    int Send(const std::string& data) override {
        if (sim_box.stall) {
            sim_event("stalled");
            while (sim_box.stall && connected_) {
                std::this_thread::sleep_for(std::chrono::milliseconds(1));
            }
        }
        size_t sent = 0;
        while (connected_ && sent < data.size()) {
            int count = sim_send(socket_, data.data() + sent, data.size() - sent);
            if (count <= 0) {
                return count;
            }
            sent += count;
        }
        return connected_ ? static_cast<int>(sent) : -1;
    }

    static void CutAll() {
        std::lock_guard lock(open_mutex_);
        for (auto socket : open_) {
            sim_shutdown(socket);
        }
    }

private:
    void Receive() {
        std::string data;
        while (connected_) {
            data.resize(1500);
            int count = sim_receive(socket_, data.data(), data.size());
            if (count <= 0) {
                if (connected_.exchange(false) && disconnect_callback_) {
                    disconnect_callback_();
                }
                break;
            }
            data.resize(count);
            if (stream_callback_) {
                stream_callback_(data);
            }
        }
    }

    long long socket_ = -1;
    std::thread receiver_;
    static inline std::mutex open_mutex_;
    static inline std::vector<long long> open_;
};

EspNetwork::EspNetwork() {}
EspNetwork::~EspNetwork() {}
std::unique_ptr<Tcp> EspNetwork::CreateTcp(int) { return std::make_unique<HostTcp>(); }
std::unique_ptr<Http> EspNetwork::CreateHttp(int id) { return std::make_unique<HttpClient>(this, id); }
std::unique_ptr<WebSocket> EspNetwork::CreateWebSocket(int id) { return std::make_unique<WebSocket>(this, id); }
std::unique_ptr<Tcp> EspNetwork::CreateSsl(int) { esp_system_abort("a TLS connection was opened"); }
std::unique_ptr<Udp> EspNetwork::CreateUdp(int) { esp_system_abort("a UDP connection was opened"); }
std::unique_ptr<Mqtt> EspNetwork::CreateMqtt(int) { esp_system_abort("an MQTT connection was opened"); }

static struct WifiState {
    std::mutex mutex;
    std::function<void(WifiEvent, const std::string&)> callback;
    bool station = false, connected = false, setup = false;
} wifi_state;

static void tell_wifi(WifiEvent event, const std::string& data = "") {
    std::function<void(WifiEvent, const std::string&)> callback;
    {
        std::lock_guard lock(wifi_state.mutex);
        callback = wifi_state.callback;
    }
    if (callback) {
        callback(event, data);
    }
}

WifiManager& WifiManager::GetInstance() {
    static WifiManager instance;
    return instance;
}
bool WifiManager::Initialize(const WifiManagerConfig&) { return true; }
void WifiManager::SetEventCallback(std::function<void(WifiEvent, const std::string&)> callback) {
    std::lock_guard lock(wifi_state.mutex);
    wifi_state.callback = std::move(callback);
}
bool WifiManager::IsConnected() const {
    std::lock_guard lock(wifi_state.mutex);
    return wifi_state.connected;
}
bool WifiManager::IsConfigMode() const {
    std::lock_guard lock(wifi_state.mutex);
    return wifi_state.setup;
}

// Joins the home network if it is there, as the station does in its own task.
static void join_wifi() {
    std::thread([] {
        tell_wifi(WifiEvent::Scanning);
        vTaskDelay(500);
        {
            std::scoped_lock lock(wifi_state.mutex, sim_box.mutex);
            if (!wifi_state.station || !sim_box.wifi || wifi_state.connected) {
                return;
            }
            wifi_state.connected = true;
        }
        tell_wifi(WifiEvent::Connecting, "Synthetic home");
        tell_wifi(WifiEvent::Connected, "Synthetic home");
    }).detach();
}
void WifiManager::StartStation() {
    {
        std::lock_guard lock(wifi_state.mutex);
        wifi_state.station = true;
    }
    join_wifi();
}
void WifiManager::StopStation() {
    {
        std::lock_guard lock(wifi_state.mutex);
        if (!wifi_state.station) {
            return;
        }
        wifi_state.station = wifi_state.connected = false;
    }
    tell_wifi(WifiEvent::Disconnected);
}
void WifiManager::StartConfigAp() {
    {
        std::lock_guard lock(wifi_state.mutex);
        wifi_state.setup = true;
    }
    tell_wifi(WifiEvent::ConfigModeEnter);
}
void sim_wifi(bool on) {
    bool lost;
    {
        std::scoped_lock lock(wifi_state.mutex, sim_box.mutex);
        sim_box.wifi = on;
        lost = !on && wifi_state.connected;
        wifi_state.connected = wifi_state.connected && on;
    }
    if (on) {
        join_wifi();
    } else if (lost) {
        HostTcp::CutAll();
        tell_wifi(WifiEvent::Disconnected);
    }
}

// What the web page of the setup component does when it is sent a form: it saves the server that
// came with it, although the page has no such field, and then leaves the setup.
void sim_wifi_setup(const std::string& server) {
    nvs_handle_t settings;
    ESP_ERROR_CHECK(nvs_open("wifi", NVS_READWRITE, &settings));
    ESP_ERROR_CHECK(nvs_set_str(settings, "ota_url", server.c_str()));
    ESP_ERROR_CHECK(nvs_set_str(settings, "ssid", "Synthetic home"));
    ESP_ERROR_CHECK(nvs_commit(settings));
    nvs_close(settings);
    SsidManager::GetInstance().AddSsid("Synthetic home");
    {
        std::lock_guard lock(wifi_state.mutex);
        wifi_state.setup = false;
    }
    std::thread([] { tell_wifi(WifiEvent::ConfigModeExit); }).detach();
}

SsidManager& SsidManager::GetInstance() {
    static SsidManager& instance = [] -> SsidManager& {
        static SsidManager manager;
        nvs_handle_t settings;
        size_t length = 0;
        bool saved = false;
        if (nvs_open("wifi", NVS_READONLY, &settings) == ESP_OK) {
            saved = nvs_get_str(settings, "ssid", nullptr, &length) == ESP_OK;
            nvs_close(settings);
        }
        if (saved || sim_options.wifi_known) {
            manager.AddSsid("Synthetic home");
        }
        return manager;
    }();
    return instance;
}
