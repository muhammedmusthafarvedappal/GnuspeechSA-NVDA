#ifndef GNUSPEECH_SA_C_API_H
#define GNUSPEECH_SA_C_API_H

#ifdef _WIN32
  #define GS_EXPORT __declspec(dllexport)
#else
  #define GS_EXPORT __attribute__((visibility("default")))
#endif

extern "C" {

GS_EXPORT int gnuspeech_initialize(const char* configDir);
GS_EXPORT int gnuspeech_synthesize(const char* text, short** outBuffer, int* outSampleCount, int* outSampleRate, int** outIndexBuffer, int* outIndexCount);
GS_EXPORT int gnuspeech_set_voice(const char* voiceName);
GS_EXPORT int gnuspeech_set_rate(double tempo);
GS_EXPORT int gnuspeech_set_pitch(double pitchOffset);
GS_EXPORT int gnuspeech_set_volume(double volume);
GS_EXPORT void gnuspeech_shutdown();

}

#endif // GNUSPEECH_SA_C_API_H
