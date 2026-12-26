// Pebbo body on an ESP32-S3-BOX-3, plugged into the BOX-3 BRACKET.
// Based on main/boards/espressif/esp32-s3-box-3/esp_box3_board.cc of xiaozhi-esp32 (MIT).
// Changes for Pebbo:
// - a warm WS2812B light chain (ring, wings, cap) on the bracket's PMOD header;
// - Pebbo listens all the time once it is connected, because the core recognises
//   "Hey Pebbo" itself. The BOOT button pauses and resumes listening, and a pause
//   lasts until it is pressed again, also over a restart. Held for five seconds it opens
//   the Wi-Fi setup;
// - light, face and text show when Pebbo is paused or cannot reach the core;
// - light and screen are dimmed at night, by the time that the core sends;
// - a tap on the screen makes Pebbo laugh;
// - a body that was removed in the control centre asks to be paired again;
// - the network reaches the Pebbo core and nothing else (core_only_network.h).
#include "wifi_board.h"
#include "led/circular_strip.h"
#include <esp_timer.h>
#include "codecs/box_audio_codec.h"
#include "display/display.h"
#include "display/lcd_display.h"
#include "esp_lcd_ili9341.h"
#include "application.h"
#include "assets/lang_config.h"
#include "button.h"
#include "config.h"
#include "core_only_network.h"
#include "settings.h"
#include "touch_panel.h"

#include <esp_log.h>
#include <esp_system.h>
#include <esp_lcd_panel_vendor.h>
#include <driver/i2c_master.h>
#include <driver/spi_common.h>
#include <sys/time.h>
#include <time.h>

#include <algorithm>
#include <atomic>
#include <cstring>
#include <mutex>
#include <string>

#define TAG "PebboBox3Board"

// Init ili9341 by custom cmd
static const ili9341_lcd_init_cmd_t vendor_specific_init[] = {
    {0xC8, (uint8_t []){0xFF, 0x93, 0x42}, 3, 0},
    {0xC0, (uint8_t []){0x0E, 0x0E}, 2, 0},
    {0xC5, (uint8_t []){0xD0}, 1, 0},
    {0xC1, (uint8_t []){0x02}, 1, 0},
    {0xB4, (uint8_t []){0x02}, 1, 0},
    {0xE0, (uint8_t []){0x00, 0x03, 0x08, 0x06, 0x13, 0x09, 0x39, 0x39, 0x48, 0x02, 0x0a, 0x08, 0x17, 0x17, 0x0F}, 15, 0},
    {0xE1, (uint8_t []){0x00, 0x28, 0x29, 0x01, 0x0d, 0x03, 0x3f, 0x33, 0x52, 0x04, 0x0f, 0x0e, 0x37, 0x38, 0x0F}, 15, 0},

    {0xB1, (uint8_t []){00, 0x1B}, 2, 0},
    {0x36, (uint8_t []){0x08}, 1, 0},
    {0x3A, (uint8_t []){0x55}, 1, 0},
    {0xB7, (uint8_t []){0x06}, 1, 0},

    {0x11, (uint8_t []){0}, 0x80, 0},
    {0x29, (uint8_t []){0}, 0x80, 0},

    {0, (uint8_t []){0}, 0xff, 0},
};

constexpr int kNightStartHour = 22;
constexpr int kNightEndHour = 7;
constexpr int kNightBrightness = 10;
constexpr int64_t kLaughMs = 2000;
constexpr int kHoldForSetupMs = 5000;
// Seconds before the next attempt to open the conversation. The first is doubled with every
// attempt that failed. A conversation that did not last is a failed attempt, too.
constexpr int kFirstWaitSeconds = 2;
constexpr int kLongestWaitSeconds = 30;
constexpr int kSteadySeconds = 30;
// Attempts that the core refused before the body restarts and asks to be paired again, and
// how long it must have been running, so that it never restarts in a quick loop.
constexpr int kMaxRefusals = 3;
constexpr int64_t kMinUptimeForRestartMs = 120 * 1000;
// If a restart did not help, because the core says that the body is paired and still refuses
// to talk, the next one waits longer.
constexpr int64_t kMinUptimeForNextRestartMs = 60 * 60 * 1000;

int64_t NowMs() { return esp_timer_get_time() / 1000; }

// The core sends the household's local time at every start. Without it there is no night.
bool IsNight() {
    timeval now = {};
    gettimeofday(&now, nullptr);
    time_t seconds = now.tv_sec;
    tm local = {};
    gmtime_r(&seconds, &local);
    return local.tm_year >= 2025 - 1900 &&
           (local.tm_hour >= kNightStartHour || local.tm_hour < kNightEndHour);
}

// While Pebbo is being set up, its codes and hints matter more than a pause.
bool IsSettingUp(DeviceState state) {
    return !IsInConversation(state) && state != kDeviceStateIdle && state != kDeviceStateNotifying;
}

// Pebbo's light: a warm glow like the concept, never the default red and green.
class PebboGlow : public CircularStrip {
public:
    PebboGlow(gpio_num_t gpio, uint16_t count) : CircularStrip(gpio, count) {}

    // Called in the task of the button, so that a pause shows even while the main task is busy.
    // The strip has a lock of its own, and its timer changes the colours in the same task.
    void Pause(bool paused) {
        paused_ = paused;
        OnStateChanged();
    }

    // Called in the main task, as the firmware calls OnStateChanged.
    void Show(bool paused, bool unreachable, bool night) {
        if (paused != paused_ || unreachable != unreachable_ || night != night_) {
            paused_ = paused;
            unreachable_ = unreachable;
            night_ = night;
            OnStateChanged();
        }
    }

    void OnStateChanged() override {
        const StripColor off = {0, 0, 0};
        const StripColor ember = Dimmed({12, 5, 1});
        const StripColor warm = Dimmed({48, 22, 6});
        const StripColor bright = Dimmed({80, 40, 12});
        const StripColor lavender = Dimmed({14, 8, 24});
        const StripColor red = Dimmed({24, 0, 0});
        auto state = Application::GetInstance().GetDeviceState();
        if (paused_ && !IsSettingUp(state)) {
            SetAllColor(red);
            return;
        }
        if (unreachable_ && (state == kDeviceStateIdle || state == kDeviceStateConnecting)) {
            Breathe(off, lavender, 80);
            return;
        }
        switch (state) {
            case kDeviceStateStarting:
                Scroll(off, lavender, 4, 80);
                break;
            case kDeviceStateWifiConfiguring:
            case kDeviceStateActivating:
                Breathe(off, lavender, 40);
                break;
            case kDeviceStateConnecting:
                Breathe(ember, warm, 30);
                break;
            case kDeviceStateSpeaking:
            case kDeviceStateNotifying:
                Breathe(warm, bright, 20);
                break;
            case kDeviceStateUpgrading:
                Blink(lavender, 100);
                break;
            case kDeviceStateFatalError:
                Blink(red, 300);
                break;
            default:
                SetAllColor(ember);
                break;
        }
    }

private:
    // A quarter of the light at night, but never nothing.
    StripColor Dimmed(StripColor color) const {
        auto dim = [this](uint8_t value) {
            return static_cast<uint8_t>(night_ ? (value + 3) / 4 : value);
        };
        return {dim(color.red), dim(color.green), dim(color.blue)};
    }

    std::atomic<bool> paused_ = false;
    std::atomic<bool> unreachable_ = false;
    std::atomic<bool> night_ = false;
};

// Pebbo's screen: remembers the face, so that it comes back after a laugh, and shows a pause
// in the face and in words.
class PebboScreen : public SpiLcdDisplay {
public:
    using SpiLcdDisplay::SpiLcdDisplay;

    bool SetEmotion(const char* emotion) override {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            face_ = emotion == nullptr ? "neutral" : emotion;
        }
        return ShowFace();
    }

    void SetChatMessage(const char* role, const char* content) override {
        if (IsPaused()) {
            SpiLcdDisplay::SetChatMessage("system", kPauseText);
        } else {
            SpiLcdDisplay::SetChatMessage(role, content);
        }
    }

    void ClearChatMessages() override {
        SpiLcdDisplay::ClearChatMessages();
        if (IsPaused()) {
            SpiLcdDisplay::SetChatMessage("system", kPauseText);
        }
    }

    void StartPaused(bool paused) { paused_ = paused; }

    void Pause(bool paused) {
        paused_ = paused;
        if (!IsSettingUp(Application::GetInstance().GetDeviceState())) {
            SetEmotion("neutral");
            SetChatMessage("system", "");
        }
    }

    void Laugh(bool laughing) {
        laughing_ = laughing;
        ShowFace();
    }

private:
    static constexpr const char* kPauseText =
        "Pause. Ich höre erst wieder zu, wenn du den Knopf drückst.";

    bool IsPaused() const {
        return paused_ && !IsSettingUp(Application::GetInstance().GetDeviceState());
    }

    bool ShowFace() {
        std::string face;
        {
            std::lock_guard<std::mutex> lock(mutex_);
            face = laughing_ ? "laughing" : IsPaused() ? "sleepy" : face_;
        }
        return SpiLcdDisplay::SetEmotion(face.c_str());
    }

    std::mutex mutex_;
    std::string face_ = "neutral";
    std::atomic<bool> paused_ = false;
    std::atomic<bool> laughing_ = false;
};

class PebboBox3Board : public WifiBoard {
private:
    i2c_master_bus_handle_t i2c_bus_;
    Button boot_button_;
    PebboScreen* display_;
    PebboGlow* glow_;
    TouchPanel* touch_ = nullptr;
    esp_timer_handle_t pulse_timer_ = nullptr;
    esp_timer_handle_t touch_timer_ = nullptr;

    // Used by the main task only.
    bool night_ = false;
    bool attempting_ = false;       // The conversation was opened, and it is not over yet.
    bool has_talked_ = false;       // There was a conversation since the start.
    unsigned refused_before_ = 0;   // Refusals of the core before that attempt.
    int talk_seconds_ = 0;
    int idle_seconds_ = 0;
    int failures_ = 0;
    int refusals_ = 0;
    std::atomic<bool> pulse_pending_ = false;

    // Used by the timer task only.
    int64_t laugh_until_ = 0;

    void StartTimer(esp_timer_handle_t* timer, const char* name, int interval_ms, void (*callback)(void*)) {
        esp_timer_create_args_t args = {
            .callback = callback,
            .arg = this,
            .dispatch_method = ESP_TIMER_TASK,
            .name = name,
            .skip_unhandled_events = true,
        };
        ESP_ERROR_CHECK(esp_timer_create(&args, timer));
        ESP_ERROR_CHECK(esp_timer_start_periodic(*timer, interval_ms * 1000));
    }

    void InitializeTimers() {
        StartTimer(&pulse_timer_, "pebbo_pulse", 1000, [](void* arg) {
            auto* board = static_cast<PebboBox3Board*>(arg);
            // The main task may be busy for a while, for example connecting.
            if (!board->pulse_pending_.exchange(true)) {
                Application::GetInstance().Schedule([board]() {
                    board->pulse_pending_ = false;
                    board->Pulse();
                });
            }
        });
        StartTimer(&touch_timer_, "pebbo_touch", 100,
                   [](void* arg) { static_cast<PebboBox3Board*>(arg)->CheckTouch(); });
    }

    // Once a second, in the main task.
    void Pulse() {
        CheckNight();
        CheckListening();
        glow_->Show(Application::GetInstance().IsPaused(), failures_ >= 2, night_);
    }

    void CheckNight() {
        if (bool night = IsNight(); night != night_) {
            night_ = night;
            if (!night) {
                GetBacklight()->RestoreBrightness();
            } else if (GetBacklight()->brightness() > kNightBrightness) {
                GetBacklight()->SetBrightness(kNightBrightness);
            }
        }
    }

    // Opens the conversation again whenever Pebbo is idle, with a longer wait after each failure
    // so a core that is busy or out of reach is not hammered.
    void CheckListening() {
        auto& app = Application::GetInstance();
        auto state = app.GetDeviceState();
        if (app.IsPaused()) {
            if (IsInConversation(state)) {
                app.EndConversation();
            }
            ForgetAttempts();
            return;
        }
        if (state == kDeviceStateListening || state == kDeviceStateSpeaking) {
            has_talked_ = true;
            refusals_ = 0;
            if (++talk_seconds_ == kSteadySeconds) {
                failures_ = 0;
                ESP_LOGI(TAG, "The conversation lasts");
            }
        }
        if (state != kDeviceStateIdle) {
            idle_seconds_ = 0;
            return;
        }
        if (attempting_) {
            attempting_ = false;
            // Only a core that refuses the conversation itself says that this body is not
            // paired. One that is off, busy or hangs up says nothing about that.
            refusals_ = CoreOnlyNetwork::Refusals() == refused_before_ ? 0 : refusals_ + 1;
            if (talk_seconds_ < kSteadySeconds) {
                failures_++;
                ESP_LOGI(TAG, "Asking the core again in %d s", Wait());
            }
            talk_seconds_ = 0;
        }
        if (refusals_ >= kMaxRefusals && NowMs() >= MinUptimeForRestart()) {
            ESP_LOGW(TAG, "The core refuses this body; restarting to be paired again");
            app.Reboot();
            return;
        }
        if (++idle_seconds_ < Wait()) {
            return;
        }
        idle_seconds_ = 0;
        attempting_ = true;
        refused_before_ = CoreOnlyNetwork::Refusals();
        ESP_LOGI(TAG, "Opening the conversation");
        app.ToggleChatState();
    }

    int Wait() const {
        int wait = kFirstWaitSeconds;
        for (int i = 0; i < failures_ && wait < kLongestWaitSeconds; i++) {
            wait *= 2;
        }
        return std::min(wait, kLongestWaitSeconds);
    }

    int64_t MinUptimeForRestart() const {
        return has_talked_ || esp_reset_reason() != ESP_RST_SW ? kMinUptimeForRestartMs
                                                               : kMinUptimeForNextRestartMs;
    }

    void ForgetAttempts() {
        attempting_ = false;
        talk_seconds_ = 0;
        idle_seconds_ = 0;
        failures_ = 0;
        refusals_ = 0;
    }

    // In the task of the button. The pause counts and is saved at once, because the main task may
    // be busy for a while or never get to it: before a restart, or when the power is cut. The
    // same task takes every click, so the last one also has the last word in the flash.
    //
    // That task is esp_timer's, with a stack of 3.5 KB in internal memory, as writing to the
    // flash requires. The deepest way from here through NVS to the flash driver needs about 2 KB.
    // That is an estimate, not a measurement: the frames of an earlier image added up. Saving
    // holds up the other timers for a moment, as in other boards, which save the volume here.
    void TogglePause() {
        auto& app = Application::GetInstance();
        if (IsSettingUp(app.GetDeviceState())) {
            return;  // Nothing would show the pause.
        }
        bool paused = !app.IsPaused();
        app.SetPaused(paused);
        Settings("pebbo", true).SetInt("paused", paused);
        glow_->Pause(paused);
        app.Schedule([this]() {
            bool paused = Application::GetInstance().IsPaused();  // Of the last click.
            ForgetAttempts();
            display_->Pause(paused);
            glow_->Show(paused, false, night_);
            // Also without news: this task may have changed the colour during the click.
            glow_->OnStateChanged();
        });
    }

    // In the task of the button. The restart leads to the setup from everything the body can be
    // doing, also while it waits for a core that is not in this network. See StartNetwork().
    void RestartIntoSetup() {
        GetDisplay()->ShowNotification(Lang::Strings::ENTERING_WIFI_CONFIG_MODE);
        Settings("pebbo", true).SetInt("setup", 1);
        Application::GetInstance().Schedule([]() { Application::GetInstance().Reboot(); });
    }

    void CheckTouch() {
        auto& app = Application::GetInstance();
        if (laugh_until_ != 0 && NowMs() >= laugh_until_) {
            laugh_until_ = 0;
            app.Schedule([this]() { display_->Laugh(false); });
        }
        auto state = app.GetDeviceState();
        if (touch_->Tapped() && !IsSettingUp(state) && state != kDeviceStateSpeaking) {
            if (laugh_until_ == 0) {
                app.Schedule([this]() { display_->Laugh(true); });
            }
            laugh_until_ = NowMs() + kLaughMs;
        }
    }

    void InitializeI2c() {
        // Initialize I2C peripheral
        i2c_master_bus_config_t i2c_bus_cfg = {
            .i2c_port = (i2c_port_t)1,
            .sda_io_num = AUDIO_CODEC_I2C_SDA_PIN,
            .scl_io_num = AUDIO_CODEC_I2C_SCL_PIN,
            .clk_source = I2C_CLK_SRC_DEFAULT,
            .glitch_ignore_cnt = 7,
            .intr_priority = 0,
            .trans_queue_depth = 0,
            .flags = {
                .enable_internal_pullup = 1,
            },
        };
        ESP_ERROR_CHECK(i2c_new_master_bus(&i2c_bus_cfg, &i2c_bus_));
    }

    void InitializeSpi() {
        spi_bus_config_t buscfg = {};
        buscfg.mosi_io_num = GPIO_NUM_6;
        buscfg.miso_io_num = GPIO_NUM_NC;
        buscfg.sclk_io_num = GPIO_NUM_7;
        buscfg.quadwp_io_num = GPIO_NUM_NC;
        buscfg.quadhd_io_num = GPIO_NUM_NC;
        buscfg.max_transfer_sz = DISPLAY_WIDTH * DISPLAY_HEIGHT * sizeof(uint16_t);
        ESP_ERROR_CHECK(spi_bus_initialize(SPI3_HOST, &buscfg, SPI_DMA_CH_AUTO));
    }

    void InitializeButtons() {
        // A click pauses listening, the next one resumes it. A double click does nothing: in the
        // original it switches the echo cancellation, without which Pebbo hears itself.
        boot_button_.OnClick([this]() { TogglePause(); });
        boot_button_.OnLongPress([this]() { RestartIntoSetup(); });
    }

    void InitializeIli9341Display() {
        esp_lcd_panel_io_handle_t panel_io = nullptr;
        esp_lcd_panel_handle_t panel = nullptr;

        // 液晶屏控制IO初始化
        ESP_LOGD(TAG, "Install panel IO");
        esp_lcd_panel_io_spi_config_t io_config = {};
        io_config.cs_gpio_num = GPIO_NUM_5;
        io_config.dc_gpio_num = GPIO_NUM_4;
        io_config.spi_mode = 0;
        io_config.pclk_hz = 40 * 1000 * 1000;
        io_config.trans_queue_depth = 10;
        io_config.lcd_cmd_bits = 8;
        io_config.lcd_param_bits = 8;
        ESP_ERROR_CHECK(esp_lcd_new_panel_io_spi(SPI3_HOST, &io_config, &panel_io));

        // 初始化液晶屏驱动芯片
        ESP_LOGD(TAG, "Install LCD driver");
        const ili9341_vendor_config_t vendor_config = {
            .init_cmds = &vendor_specific_init[0],
            .init_cmds_size = sizeof(vendor_specific_init) / sizeof(ili9341_lcd_init_cmd_t),
        };

        esp_lcd_panel_dev_config_t panel_config = {};
        panel_config.reset_gpio_num = GPIO_NUM_48;
        panel_config.flags.reset_active_high = 1,
        panel_config.rgb_ele_order = LCD_RGB_ELEMENT_ORDER_RGB;
        panel_config.bits_per_pixel = 16;
        panel_config.vendor_config = (void *)&vendor_config;
        ESP_ERROR_CHECK(esp_lcd_new_panel_ili9341(panel_io, &panel_config, &panel));
        
        esp_lcd_panel_reset(panel);
        esp_lcd_panel_init(panel);
        esp_lcd_panel_invert_color(panel, DISPLAY_BACKLIGHT_OUTPUT_INVERT);
        esp_lcd_panel_swap_xy(panel, DISPLAY_SWAP_XY);
        esp_lcd_panel_mirror(panel, DISPLAY_MIRROR_X, DISPLAY_MIRROR_Y);
        esp_lcd_panel_disp_on_off(panel, true);

        display_ = new PebboScreen(panel_io, panel,
            DISPLAY_WIDTH, DISPLAY_HEIGHT, DISPLAY_OFFSET_X, DISPLAY_OFFSET_Y, DISPLAY_MIRROR_X, DISPLAY_MIRROR_Y, DISPLAY_SWAP_XY);
    }

public:
    PebboBox3Board() : boot_button_(BOOT_BUTTON_GPIO, false, kHoldForSetupMs) {
        CoreOnlyNetwork::ForgetOtherServers();
        InitializeI2c();
        InitializeSpi();
        InitializeIli9341Display();
        glow_ = new PebboGlow(PEBBO_LED_GPIO, PEBBO_LED_COUNT);
        InitializeButtons();
        GetBacklight()->RestoreBrightness();
        touch_ = new TouchPanel(i2c_bus_);
        bool paused = Settings("pebbo").GetInt("paused") != 0;
        Application::GetInstance().SetPaused(paused);
        display_->StartPaused(paused);
        InitializeTimers();
    }

    virtual void StartNetwork() override {
        WifiBoard::StartNetwork();
        bool setup = Settings("pebbo").GetInt("setup") != 0;
        if (setup) {
            // Once only: switched off and on, the body looks for its saved Wi-Fi again.
            Settings("pebbo", true).EraseKey("setup");
            EnterWifiConfigMode();
        }
    }

    virtual NetworkInterface* GetNetwork() override {
        static CoreOnlyNetwork network;
        return &network;
    }

    virtual Led* GetLed() override {
        return glow_;
    }

    virtual AudioCodec* GetAudioCodec() override {
        static BoxAudioCodec audio_codec(
            i2c_bus_, 
            AUDIO_INPUT_SAMPLE_RATE, 
            AUDIO_OUTPUT_SAMPLE_RATE,
            AUDIO_I2S_GPIO_MCLK, 
            AUDIO_I2S_GPIO_BCLK, 
            AUDIO_I2S_GPIO_WS, 
            AUDIO_I2S_GPIO_DOUT, 
            AUDIO_I2S_GPIO_DIN,
            AUDIO_CODEC_PA_PIN, 
            AUDIO_CODEC_ES8311_ADDR, 
            AUDIO_CODEC_ES7210_ADDR, 
            AUDIO_INPUT_REFERENCE);
        return &audio_codec;
    }

    virtual Display* GetDisplay() override {
        return display_;
    }

    virtual Backlight* GetBacklight() override {
        static PwmBacklight backlight(DISPLAY_BACKLIGHT_PIN, DISPLAY_BACKLIGHT_OUTPUT_INVERT);
        return &backlight;
    }
};

DECLARE_BOARD(PebboBox3Board);
