// The parts of ESP-IDF and of its components that the firmware uses, for the host simulator.
// Every header name the firmware asks for leads here (see build_simulator.py). Types and
// names match the originals; the behaviour is in sim_idf.cc and is only as deep as the
// firmware can notice.
#pragma once

#include <sys/time.h>
#include <time.h>

#include <cassert>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <memory>
#include <string>
#include <vector>

// -- settings of the build (sdkconfig.h) --------------------------------------------------

#define CONFIG_IDF_TARGET_ESP32S3 1
#define CONFIG_USE_AUDIO_PROCESSOR 1
#define CONFIG_USE_DEVICE_AEC 1
#define CONFIG_USE_HOTSPOT_WIFI_PROVISIONING 1
#define CONFIG_WAKE_WORD_DISABLED 1
// The display is a fake, so the LVGL part of the firmware stays out.
#define CONFIG_USE_EMOTE_MESSAGE_STYLE 1
#ifndef CONFIG_OTA_URL
#define CONFIG_OTA_URL sim_core_url()
#endif
const char* sim_core_url();

// The clock of the body is its own: never touch the one of the computer.
int sim_settimeofday(const struct timeval* now, const void* zone);
int sim_gettimeofday(struct timeval* now, void* zone);
#ifdef _WIN32
inline struct tm* gmtime_r(const time_t* seconds, struct tm* result) {
    return gmtime_s(result, seconds) == 0 ? result : nullptr;
}
#endif
#define settimeofday sim_settimeofday
#define gettimeofday sim_gettimeofday

// -- errors and log -----------------------------------------------------------------------

typedef int esp_err_t;
enum {
    ESP_OK = 0,
    ESP_FAIL = -1,
    ESP_ERR_NO_MEM = 0x101,
    ESP_ERR_INVALID_ARG = 0x102,
    ESP_ERR_INVALID_STATE = 0x103,
    ESP_ERR_NOT_FOUND = 0x105,
    ESP_ERR_NOT_SUPPORTED = 0x106,
    ESP_ERR_TIMEOUT = 0x107,
    ESP_ERR_NVS_NOT_FOUND = 0x1102,
    ESP_ERR_OTA_VALIDATE_FAILED = 0x1503,
};
const char* esp_err_to_name(esp_err_t error);
[[noreturn]] void esp_system_abort(const char* reason);

void sim_log(char level, const char* tag, const char* format, ...);
#define ESP_LOGE(tag, ...) sim_log('E', tag, __VA_ARGS__)
#define ESP_LOGW(tag, ...) sim_log('W', tag, __VA_ARGS__)
#define ESP_LOGI(tag, ...) sim_log('I', tag, __VA_ARGS__)
#define ESP_LOGD(tag, ...) ((void)(tag))
#define ESP_LOGV(tag, ...) ((void)(tag))
#define ESP_ERROR_CHECK(expression)                       \
    do {                                                  \
        if ((expression) != ESP_OK) {                     \
            esp_system_abort("ESP_ERROR_CHECK: " #expression); \
        }                                                 \
    } while (0)

// -- FreeRTOS -----------------------------------------------------------------------------

typedef uint32_t TickType_t;
typedef int BaseType_t;
typedef unsigned UBaseType_t;
typedef uint32_t EventBits_t;
typedef uint8_t StackType_t;
struct StaticTask_t {
    void* unused;
};
typedef struct SimTask* TaskHandle_t;
typedef struct SimEventGroup* EventGroupHandle_t;
#define pdTRUE 1
#define pdFALSE 0
#define pdPASS 1
#define portMAX_DELAY 0xffffffffu
#define portTICK_PERIOD_MS 1
#define pdMS_TO_TICKS(ms) ((TickType_t)(ms))
#define BIT0 1
#define BIT1 2
#define tskNO_AFFINITY 0x7fffffff

BaseType_t xTaskCreate(void (*task)(void*), const char* name, uint32_t stack, void* argument, UBaseType_t priority,
                       TaskHandle_t* handle);
BaseType_t xTaskCreatePinnedToCore(void (*task)(void*), const char* name, uint32_t stack, void* argument,
                                   UBaseType_t priority, TaskHandle_t* handle, int core);
TaskHandle_t xTaskCreateStatic(void (*task)(void*), const char* name, uint32_t stack, void* argument,
                               UBaseType_t priority, StackType_t* stack_buffer, StaticTask_t* task_buffer);
void vTaskDelete(TaskHandle_t task);
void vTaskDelay(TickType_t ticks);
void vTaskPrioritySet(TaskHandle_t task, UBaseType_t priority);
UBaseType_t uxTaskPriorityGet(TaskHandle_t task);
TickType_t xTaskGetTickCount();
EventGroupHandle_t xEventGroupCreate();
void vEventGroupDelete(EventGroupHandle_t group);
EventBits_t xEventGroupSetBits(EventGroupHandle_t group, EventBits_t bits);
EventBits_t xEventGroupClearBits(EventGroupHandle_t group, EventBits_t bits);
EventBits_t xEventGroupGetBits(EventGroupHandle_t group);
EventBits_t xEventGroupWaitBits(EventGroupHandle_t group, EventBits_t bits, BaseType_t clear, BaseType_t all,
                                TickType_t ticks);

// -- timers, system, memory ---------------------------------------------------------------

typedef struct SimTimer* esp_timer_handle_t;
enum esp_timer_dispatch_t { ESP_TIMER_TASK };
struct esp_timer_create_args_t {
    void (*callback)(void* arg);
    void* arg;
    esp_timer_dispatch_t dispatch_method;
    const char* name;
    bool skip_unhandled_events;
};
esp_err_t esp_timer_create(const esp_timer_create_args_t* args, esp_timer_handle_t* timer);
esp_err_t esp_timer_start_once(esp_timer_handle_t timer, uint64_t microseconds);
esp_err_t esp_timer_start_periodic(esp_timer_handle_t timer, uint64_t microseconds);
esp_err_t esp_timer_stop(esp_timer_handle_t timer);
esp_err_t esp_timer_delete(esp_timer_handle_t timer);
int64_t esp_timer_get_time();

enum esp_reset_reason_t {
    ESP_RST_UNKNOWN,
    ESP_RST_POWERON,
    ESP_RST_EXT,
    ESP_RST_SW,
    ESP_RST_PANIC,
    ESP_RST_INT_WDT,
    ESP_RST_TASK_WDT,
    ESP_RST_WDT,
    ESP_RST_DEEPSLEEP,
    ESP_RST_BROWNOUT,
    ESP_RST_SDIO,
    ESP_RST_USB,
    ESP_RST_JTAG,
    ESP_RST_EFUSE,
    ESP_RST_PWR_GLITCH,
    ESP_RST_CPU_LOCKUP,
};
esp_reset_reason_t esp_reset_reason();
[[noreturn]] void esp_restart();
void esp_fill_random(void* buffer, size_t size);
enum esp_mac_type_t { ESP_MAC_WIFI_STA };
esp_err_t esp_read_mac(uint8_t* mac, esp_mac_type_t type);
struct esp_chip_info_t {
    int model;
    uint32_t features;
    uint16_t revision;
    uint8_t cores;
};
void esp_chip_info(esp_chip_info_t* info);
#define ESP_IDF_VERSION_VAL(major, minor, patch) (((major) << 16) | ((minor) << 8) | (patch))
#define ESP_IDF_VERSION ESP_IDF_VERSION_VAL(6, 1, 0)

struct esp_pthread_cfg_t {
    size_t stack_size;
    size_t prio;
    bool inherit_cfg;
    const char* thread_name;
    int pin_to_core;
    uint32_t stack_alloc_caps;
};
esp_pthread_cfg_t esp_pthread_get_default_config();
esp_err_t esp_pthread_set_cfg(const esp_pthread_cfg_t* config);

#define MALLOC_CAP_INTERNAL 1
#define MALLOC_CAP_SPIRAM 2
#define MALLOC_CAP_8BIT 4
void* heap_caps_malloc(size_t size, uint32_t caps);
void heap_caps_free(void* memory);
size_t heap_caps_get_free_size(uint32_t caps);
size_t heap_caps_get_minimum_free_size(uint32_t caps);
size_t heap_caps_get_largest_free_block(uint32_t caps);
size_t heap_caps_get_total_size(uint32_t caps);

// -- settings in flash (NVS) --------------------------------------------------------------

typedef uint32_t nvs_handle_t;
enum nvs_open_mode_t { NVS_READONLY, NVS_READWRITE };
esp_err_t nvs_open(const char* space, nvs_open_mode_t mode, nvs_handle_t* handle);
void nvs_close(nvs_handle_t handle);
esp_err_t nvs_commit(nvs_handle_t handle);
esp_err_t nvs_get_str(nvs_handle_t handle, const char* key, char* value, size_t* length);
esp_err_t nvs_set_str(nvs_handle_t handle, const char* key, const char* value);
esp_err_t nvs_get_i32(nvs_handle_t handle, const char* key, int32_t* value);
esp_err_t nvs_set_i32(nvs_handle_t handle, const char* key, int32_t value);
esp_err_t nvs_get_u8(nvs_handle_t handle, const char* key, uint8_t* value);
esp_err_t nvs_set_u8(nvs_handle_t handle, const char* key, uint8_t value);
esp_err_t nvs_erase_key(nvs_handle_t handle, const char* key);
esp_err_t nvs_erase_all(nvs_handle_t handle);

// -- partitions and updates ---------------------------------------------------------------

struct esp_partition_t {
    int type, subtype;
    uint32_t address, size, erase_size;
    char label[17];
};
typedef struct SimPartitions* esp_partition_iterator_t;
typedef uint32_t esp_partition_mmap_handle_t;
#define ESP_PARTITION_TYPE_ANY 0xff
#define ESP_PARTITION_SUBTYPE_ANY 0xff
esp_partition_iterator_t esp_partition_find(int type, int subtype, const char* label);
const esp_partition_t* esp_partition_get(esp_partition_iterator_t iterator);
esp_partition_iterator_t esp_partition_next(esp_partition_iterator_t iterator);
void esp_partition_iterator_release(esp_partition_iterator_t iterator);

struct esp_app_desc_t {
    char version[32], project_name[32], time[16], date[16], idf_ver[32];
    uint8_t app_elf_sha256[32];
};
struct esp_image_header_t {
    uint8_t bytes[24];
};
struct esp_image_segment_header_t {
    uint8_t bytes[8];
};
const esp_app_desc_t* esp_app_get_description();
typedef uint32_t esp_ota_handle_t;
enum esp_ota_img_states_t { ESP_OTA_IMG_PENDING_VERIFY, ESP_OTA_IMG_VALID };
#define OTA_WITH_SEQUENTIAL_WRITES 0xfffffffe
const esp_partition_t* esp_ota_get_running_partition();
const esp_partition_t* esp_ota_get_next_update_partition(const esp_partition_t* start);
esp_err_t esp_ota_get_state_partition(const esp_partition_t* partition, esp_ota_img_states_t* state);
esp_err_t esp_ota_mark_app_valid_cancel_rollback();
esp_err_t esp_ota_begin(const esp_partition_t* partition, size_t size, esp_ota_handle_t* handle);
esp_err_t esp_ota_write(esp_ota_handle_t handle, const void* data, size_t size);
esp_err_t esp_ota_end(esp_ota_handle_t handle);
esp_err_t esp_ota_abort(esp_ota_handle_t handle);
esp_err_t esp_ota_set_boot_partition(const esp_partition_t* partition);

// -- pins, buses, display panel -----------------------------------------------------------

enum gpio_num_t {
    GPIO_NUM_NC = -1,
    GPIO_NUM_0 = 0,
    GPIO_NUM_1,
    GPIO_NUM_2,
    GPIO_NUM_3,
    GPIO_NUM_4,
    GPIO_NUM_5,
    GPIO_NUM_6,
    GPIO_NUM_7,
    GPIO_NUM_8,
    GPIO_NUM_15 = 15,
    GPIO_NUM_16,
    GPIO_NUM_17,
    GPIO_NUM_18,
    GPIO_NUM_39 = 39,
    GPIO_NUM_45 = 45,
    GPIO_NUM_46,
    GPIO_NUM_47,
    GPIO_NUM_48,
};

typedef struct SimBus* i2c_master_bus_handle_t;
typedef struct SimBus* i2c_master_dev_handle_t;
enum i2c_port_t { I2C_NUM_0, I2C_NUM_1 };
enum i2c_clock_source_t { I2C_CLK_SRC_DEFAULT };
struct i2c_master_bus_config_t {
    i2c_port_t i2c_port;
    gpio_num_t sda_io_num, scl_io_num;
    i2c_clock_source_t clk_source;
    uint8_t glitch_ignore_cnt;
    int intr_priority;
    size_t trans_queue_depth;
    struct {
        uint32_t enable_internal_pullup : 1;
    } flags;
};
esp_err_t i2c_new_master_bus(const i2c_master_bus_config_t* config, i2c_master_bus_handle_t* bus);
esp_err_t i2c_master_probe(i2c_master_bus_handle_t bus, uint16_t address, int timeout_ms);
enum { I2C_ADDR_BIT_LEN_7 };
struct i2c_device_config_t {
    int dev_addr_length;
    uint16_t device_address;
    uint32_t scl_speed_hz;
};
esp_err_t i2c_master_bus_add_device(i2c_master_bus_handle_t bus, const i2c_device_config_t* config,
                                    i2c_master_dev_handle_t* device);
esp_err_t i2c_master_transmit(i2c_master_dev_handle_t device, const uint8_t* data, size_t size, int timeout_ms);
esp_err_t i2c_master_transmit_receive(i2c_master_dev_handle_t device, const uint8_t* data, size_t size, uint8_t* answer,
                                      size_t answer_size, int timeout_ms);

enum spi_host_device_t { SPI3_HOST = 2 };
#define SPI_DMA_CH_AUTO 3
struct spi_bus_config_t {
    int mosi_io_num, miso_io_num, sclk_io_num, quadwp_io_num, quadhd_io_num, max_transfer_sz;
};
esp_err_t spi_bus_initialize(spi_host_device_t host, const spi_bus_config_t* config, int dma);

typedef struct SimPanel* esp_lcd_panel_io_handle_t;
typedef struct SimPanel* esp_lcd_panel_handle_t;
struct esp_lcd_panel_io_spi_config_t {
    int cs_gpio_num, dc_gpio_num, spi_mode;
    unsigned pclk_hz;
    size_t trans_queue_depth;
    int lcd_cmd_bits, lcd_param_bits;
};
enum { LCD_RGB_ELEMENT_ORDER_RGB };
struct esp_lcd_panel_dev_config_t {
    int reset_gpio_num, rgb_ele_order;
    uint32_t bits_per_pixel;
    struct {
        uint32_t reset_active_high : 1;
    } flags;
    void* vendor_config;
};
struct ili9341_lcd_init_cmd_t {
    int cmd;
    const void* data;
    size_t data_bytes;
    unsigned delay_ms;
};
struct ili9341_vendor_config_t {
    const ili9341_lcd_init_cmd_t* init_cmds;
    uint16_t init_cmds_size;
};
esp_err_t esp_lcd_new_panel_io_spi(spi_host_device_t host, const esp_lcd_panel_io_spi_config_t* config,
                                   esp_lcd_panel_io_handle_t* io);
esp_err_t esp_lcd_new_panel_ili9341(esp_lcd_panel_io_handle_t io, const esp_lcd_panel_dev_config_t* config,
                                    esp_lcd_panel_handle_t* panel);
esp_err_t esp_lcd_panel_reset(esp_lcd_panel_handle_t panel);
esp_err_t esp_lcd_panel_init(esp_lcd_panel_handle_t panel);
esp_err_t esp_lcd_panel_invert_color(esp_lcd_panel_handle_t panel, bool on);
esp_err_t esp_lcd_panel_swap_xy(esp_lcd_panel_handle_t panel, bool on);
esp_err_t esp_lcd_panel_mirror(esp_lcd_panel_handle_t panel, bool x, bool y);
esp_err_t esp_lcd_panel_disp_on_off(esp_lcd_panel_handle_t panel, bool on);

enum { LEDC_LOW_SPEED_MODE, LEDC_TIMER_10_BIT, LEDC_TIMER_0, LEDC_AUTO_CLK, LEDC_CHANNEL_0, LEDC_INTR_DISABLE };
struct ledc_timer_config_t {
    int speed_mode, duty_resolution, timer_num;
    uint32_t freq_hz;
    int clk_cfg;
    bool deconfigure;
};
struct ledc_channel_config_t {
    int gpio_num, speed_mode, channel, intr_type, timer_sel;
    uint32_t duty;
    int hpoint;
    struct {
        unsigned output_invert : 1;
    } flags;
};
esp_err_t ledc_timer_config(const ledc_timer_config_t* config);
esp_err_t ledc_channel_config(const ledc_channel_config_t* config);
esp_err_t ledc_set_duty(int mode, int channel, uint32_t duty);
esp_err_t ledc_update_duty(int mode, int channel);
esp_err_t ledc_stop(int mode, int channel, uint32_t level);

typedef struct SimStrip* led_strip_handle_t;
enum { LED_STRIP_COLOR_COMPONENT_FMT_GRB, LED_MODEL_WS2812 };
struct led_strip_config_t {
    int strip_gpio_num;
    uint32_t max_leds;
    int led_model, color_component_format;
};
struct led_strip_rmt_config_t {
    uint32_t resolution_hz;
};
esp_err_t led_strip_new_rmt_device(const led_strip_config_t* config, const led_strip_rmt_config_t* rmt,
                                   led_strip_handle_t* strip);
esp_err_t led_strip_set_pixel(led_strip_handle_t strip, uint32_t index, uint32_t red, uint32_t green, uint32_t blue);
esp_err_t led_strip_refresh(led_strip_handle_t strip);
esp_err_t led_strip_clear(led_strip_handle_t strip);
esp_err_t led_strip_del(led_strip_handle_t strip);

typedef struct SimButton* button_handle_t;
enum button_event_t {
    BUTTON_PRESS_DOWN,
    BUTTON_PRESS_UP,
    BUTTON_SINGLE_CLICK,
    BUTTON_DOUBLE_CLICK,
    BUTTON_MULTIPLE_CLICK,
    BUTTON_LONG_PRESS_START,
};
struct button_config_t {
    uint16_t long_press_time, short_press_time;
};
struct button_gpio_config_t {
    int32_t gpio_num;
    uint8_t active_level;
    bool enable_power_save, disable_pull;
};
union button_event_args_t {
    struct {
        uint16_t clicks;
    } multiple_clicks;
};
esp_err_t iot_button_new_gpio_device(const button_config_t* config, const button_gpio_config_t* gpio,
                                     button_handle_t* button);
esp_err_t iot_button_register_cb(button_handle_t button, button_event_t event, button_event_args_t* args,
                                 void (*callback)(void*, void*), void* data);
esp_err_t iot_button_delete(button_handle_t button);

// -- sound --------------------------------------------------------------------------------

typedef struct SimI2s* i2s_chan_handle_t;
#define ES8311_CODEC_DEFAULT_ADDR 0x30
#define ES7210_CODEC_DEFAULT_ADDR 0x80

enum { ESP_AUDIO_MONO = 1, ESP_AUDIO_BIT16 = 16, ESP_AUDIO_SAMPLE_RATE_16K = 16000, ESP_OPUS_BITRATE_AUTO = -1000 };
typedef int esp_audio_err_t;
enum { ESP_AUDIO_ERR_OK = 0, ESP_AUDIO_ERR_FAIL = -1 };
enum { ESP_AUDIO_DEC_RECOVERY_NONE };
enum esp_opus_enc_frame_duration_t {
    ESP_OPUS_ENC_FRAME_DURATION_5_MS = 5,
    ESP_OPUS_ENC_FRAME_DURATION_10_MS = 10,
    ESP_OPUS_ENC_FRAME_DURATION_20_MS = 20,
    ESP_OPUS_ENC_FRAME_DURATION_40_MS = 40,
    ESP_OPUS_ENC_FRAME_DURATION_60_MS = 60,
    ESP_OPUS_ENC_FRAME_DURATION_80_MS = 80,
    ESP_OPUS_ENC_FRAME_DURATION_100_MS = 100,
    ESP_OPUS_ENC_FRAME_DURATION_120_MS = 120,
};
typedef esp_opus_enc_frame_duration_t esp_opus_dec_frame_duration_t;
enum { ESP_OPUS_ENC_APPLICATION_AUDIO };
struct esp_opus_enc_config_t {
    int sample_rate, channel, bits_per_sample, bitrate;
    esp_opus_enc_frame_duration_t frame_duration;
    int application_mode, complexity;
    bool enable_fec, enable_dtx, enable_vbr;
};
struct esp_opus_dec_cfg_t {
    uint32_t sample_rate;
    uint8_t channel;
    esp_opus_dec_frame_duration_t frame_duration;
    bool self_delimited;
};
struct esp_audio_enc_in_frame_t {
    uint8_t* buffer;
    uint32_t len;
};
struct esp_audio_enc_out_frame_t {
    uint8_t* buffer;
    uint32_t len, encoded_bytes;
};
struct esp_audio_dec_in_raw_t {
    uint8_t* buffer;
    uint32_t len, consumed;
    int frame_recover;
};
struct esp_audio_dec_out_frame_t {
    uint8_t* buffer;
    uint32_t len, needed_size, decoded_size;
};
struct esp_audio_dec_info_t {
    uint32_t sample_rate;
};
esp_audio_err_t esp_opus_enc_open(void* config, uint32_t size, void** encoder);
esp_audio_err_t esp_opus_enc_get_frame_size(void* encoder, int* in, int* out);
esp_audio_err_t esp_opus_enc_process(void* encoder, esp_audio_enc_in_frame_t* in, esp_audio_enc_out_frame_t* out);
esp_audio_err_t esp_opus_enc_close(void* encoder);
esp_audio_err_t esp_opus_dec_open(void* config, uint32_t size, void** decoder);
esp_audio_err_t esp_opus_dec_decode(void* decoder, esp_audio_dec_in_raw_t* in, esp_audio_dec_out_frame_t* out,
                                    esp_audio_dec_info_t* info);
esp_audio_err_t esp_opus_dec_reset(void* decoder);
esp_audio_err_t esp_opus_dec_close(void* decoder);

typedef struct SimRate* esp_ae_rate_cvt_handle_t;
typedef void* esp_ae_sample_t;
enum { ESP_AE_RATE_CVT_PERF_TYPE_SPEED };
struct esp_ae_rate_cvt_cfg_t {
    uint32_t src_rate, dest_rate;
    uint8_t channel, bits_per_sample, complexity;
    int perf_type;
};
int esp_ae_rate_cvt_open(esp_ae_rate_cvt_cfg_t* config, esp_ae_rate_cvt_handle_t* handle);
int esp_ae_rate_cvt_get_max_out_sample_num(esp_ae_rate_cvt_handle_t handle, uint32_t in, uint32_t* out);
int esp_ae_rate_cvt_process(esp_ae_rate_cvt_handle_t handle, esp_ae_sample_t in, uint32_t in_samples,
                            esp_ae_sample_t out, uint32_t* out_samples);
int esp_ae_rate_cvt_reset(esp_ae_rate_cvt_handle_t handle);
void esp_ae_rate_cvt_close(esp_ae_rate_cvt_handle_t handle);

// Espressif's echo cancellation and voice detection: passes the first microphone through.
struct srmodel_list_t {
    int num;
    char** model_name;
};
srmodel_list_t* esp_srmodel_init(const char* partition);
void esp_srmodel_deinit(srmodel_list_t* models);
char* esp_srmodel_filter(srmodel_list_t* models, const char* first, const char* second);
char* esp_srmodel_get_wake_words(srmodel_list_t* models, char* name);
#define ESP_WN_PREFIX "wn"
#define ESP_MN_PREFIX "mn"
#define ESP_VADN_PREFIX "vadnet"
enum { AFE_TYPE_FD, AFE_MODE_LOW_COST, AEC_MODE_FD_LOW_COST, AEC_NLP_LEVEL_VERYAGGR, VAD_MODE_0 };
enum { AFE_MEMORY_ALLOC_MORE_PSRAM };
enum { VAD_SILENCE, VAD_SPEECH };
enum { WAKENET_NO_DETECT, WAKENET_DETECTED };
struct afe_config_t {
    bool aec_init, ns_init, vad_init, wakenet_init, agc_init;
    int aec_mode, aec_nlp_level, vad_mode, vad_min_noise_ms, memory_alloc_mode;
    char *vad_model_name, *wakenet_model_name, *wakenet_model_name_2;
    int channels;
};
struct afe_fetch_result_t {
    int16_t* data;
    int data_size, wakeup_state, wakenet_model_index, vad_state, ret_value;
};
struct esp_afe_sr_data_t;
struct esp_afe_sr_iface_t {
    esp_afe_sr_data_t* (*create_from_config)(afe_config_t* config);
    int (*feed)(esp_afe_sr_data_t* afe, const int16_t* in);
    afe_fetch_result_t* (*fetch_with_delay)(esp_afe_sr_data_t* afe, TickType_t ticks);
    int (*reset_buffer)(esp_afe_sr_data_t* afe);
    int (*get_feed_chunksize)(esp_afe_sr_data_t* afe);
    int (*get_fetch_chunksize)(esp_afe_sr_data_t* afe);
    int (*enable_wakenet)(esp_afe_sr_data_t* afe);
    int (*disable_wakenet)(esp_afe_sr_data_t* afe);
    int (*enable_aec)(esp_afe_sr_data_t* afe);
    int (*disable_aec)(esp_afe_sr_data_t* afe);
    void (*print_pipeline)(esp_afe_sr_data_t* afe);
    void (*destroy)(esp_afe_sr_data_t* afe);
};
afe_config_t* afe_config_init(const char* format, srmodel_list_t* models, int type, int mode);
void afe_config_free(afe_config_t* config);
esp_afe_sr_iface_t* esp_afe_handle_from_config(const afe_config_t* config);

// -- network ------------------------------------------------------------------------------

#ifdef _WIN32
#define htons(value) __builtin_bswap16(value)
#define ntohs(value) __builtin_bswap16(value)
#define htonl(value) __builtin_bswap32(value)
#define ntohl(value) __builtin_bswap32(value)
typedef long suseconds_t;
struct sockaddr_in {
    int unused;
};
#else
#include <arpa/inet.h>
#endif

int mbedtls_base64_encode(unsigned char* out, size_t size, size_t* written, const unsigned char* in, size_t length);
int mbedtls_base64_decode(unsigned char* out, size_t size, size_t* written, const unsigned char* in, size_t length);

enum class WifiPowerSaveLevel { LOW_POWER, BALANCED, PERFORMANCE };
enum class WifiEvent { Scanning, Connecting, Connected, Disconnected, ConfigModeEnter, ConfigModeExit };
struct WifiManagerConfig {
    std::string ssid_prefix, language, station_hostname;
    bool show_ota_config = false, show_sleep_config = false;
};
class WifiManager {
public:
    static WifiManager& GetInstance();
    bool Initialize(const WifiManagerConfig& config);
    void StartStation();
    void StopStation();
    bool IsConnected() const;
    std::string GetSsid() const { return "Synthetic home"; }
    std::string GetIpAddress() const { return "127.0.0.1"; }
    int GetRssi() const { return -50; }
    int GetChannel() const { return 1; }
    void StartConfigAp();
    bool IsConfigMode() const;
    std::string GetApSsid() const { return "Xiaozhi-0001"; }
    std::string GetApWebUrl() const { return "http://192.168.4.1"; }
    void SetPowerSaveLevel(WifiPowerSaveLevel) {}
    void SetEventCallback(std::function<void(WifiEvent, const std::string&)> callback);
};
class SsidManager {
public:
    static SsidManager& GetInstance();
    const std::vector<std::string>& GetSsidList() const { return networks_; }
    void AddSsid(const std::string& name) { networks_.push_back(name); }

private:
    std::vector<std::string> networks_;
};
namespace wifi_config {
bool IsValidOtaUrl(std::string_view url);
}

// -- display ------------------------------------------------------------------------------

struct lv_color_t {
    uint8_t blue, green, red;
};
struct lv_font_t {
    const lv_font_t* fallback;
    const void* dsc;
};
struct lv_font_fmt_txt_dsc_t {
    uint8_t bpp;
};
struct lv_img_dsc_t {
    const uint8_t* data;
};
struct lv_obj_t;
struct lv_timer_t;
#define MATERIAL_SYMBOLS_WIFI "wifi"
#define MATERIAL_SYMBOLS_WIFI_OFF "wifi_off"
#define MATERIAL_SYMBOLS_WIFI_1_BAR "wifi_1_bar"
#define MATERIAL_SYMBOLS_WIFI_2_BAR "wifi_2_bar"
