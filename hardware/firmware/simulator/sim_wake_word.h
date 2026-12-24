// Takes the place of wake_words/custom_wake_word.h. Pebbo's core hears "Hey Pebbo", so the
// firmware has no wake word of its own and never creates this.
#pragma once

#include <functional>
#include <string>
#include <vector>

#include "audio_codec.h"
#include "wake_word.h"
#include "wake_word_audio_cache.h"

class CustomWakeWord {
public:
    bool Initialize(AudioCodec*, srmodel_list_t*) { return false; }
    void FeedMono(const int16_t*, size_t) {}
    void OnWakeWordDetected(std::function<void(const std::string&)>) {}
    void Start() {}
    void Stop() {}
    void EncodeWakeWordData() {}
    bool GetWakeWordOpus(std::vector<uint8_t>&) { return false; }
    std::vector<std::string> GetWakeWords() const { return {}; }
};
