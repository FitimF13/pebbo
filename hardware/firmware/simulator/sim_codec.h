// Takes the place of codecs/box_audio_codec.h: a microphone that hears silence or a tone,
// and a speaker that counts what it plays.
#pragma once

#include "audio_codec.h"

class BoxAudioCodec : public AudioCodec {
public:
    BoxAudioCodec(void*, int input_sample_rate, int output_sample_rate, gpio_num_t, gpio_num_t, gpio_num_t, gpio_num_t,
                  gpio_num_t, gpio_num_t, uint8_t, uint8_t, bool input_reference) {
        duplex_ = true;
        input_reference_ = input_reference;
        input_channels_ = input_reference ? 2 : 1;
        input_sample_rate_ = input_sample_rate;
        output_sample_rate_ = output_sample_rate;
    }
    void EnableInput(bool enable) override;
    void EnableOutput(bool enable) override;

private:
    int Read(int16_t* samples, int count) override;
    int Write(const int16_t* samples, int count) override;
    long long phase_ = 0;
};
