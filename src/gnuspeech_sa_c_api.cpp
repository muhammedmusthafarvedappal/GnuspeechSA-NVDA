#include "gnuspeech_sa_c_api.h"
#include "trm_control_model/Model.h"
#include "trm_control_model/Controller.h"
#include "en/text_parser/TextParser.h"
#include "en/phonetic_string_parser/PhoneticStringParser.h"
#include "trm/Tube.h"
#include "global.h"
#include <memory>
#include <sstream>
#include <iostream>
#include <fstream>
#include <vector>
#include <mutex>
#ifdef _WIN32
#include <windows.h>
#endif

struct GnuspeechContext {
    std::unique_ptr<GS::TRMControlModel::Model> model;
    std::unique_ptr<GS::TRMControlModel::Controller> controller;
    std::unique_ptr<GS::En::TextParser> textParser;
    std::unique_ptr<GS::En::PhoneticStringParser> phoneticStringParser;
    std::unique_ptr<GS::TRM::Tube> tube;
    std::vector<float> audioBuffer; 
    std::vector<short> pcmBuffer;
    std::vector<int> indexBuffer;
};

static std::unique_ptr<GnuspeechContext> g_context;
static std::mutex g_mutex;

extern "C" {

GS_EXPORT int gnuspeech_initialize(const char* configDir) {
    std::lock_guard<std::mutex> lock(g_mutex);
    try {
        g_context.reset(new GnuspeechContext());
        
        g_context->model.reset(new GS::TRMControlModel::Model());
        g_context->model->load(configDir, TRM_CONTROL_MODEL_CONFIG_FILE);

        g_context->controller.reset(new GS::TRMControlModel::Controller(configDir, *g_context->model));
        const auto& trmConfig = g_context->controller->trmControlModelConfiguration();

        g_context->textParser.reset(new GS::En::TextParser(configDir,
                                            trmConfig.dictionary1File,
                                            trmConfig.dictionary2File,
                                            trmConfig.dictionary3File));
        g_context->phoneticStringParser.reset(new GS::En::PhoneticStringParser(configDir, *g_context->controller));
        
        g_context->tube.reset(new GS::TRM::Tube());

        return 0;
    } catch (const std::exception& e) {
        std::ofstream logFile("C:\\Users\\samue\\.gemini\\tmp\\gnuspeech_error.log", std::ios::app);
        if (logFile) {
            logFile << "Initialization error: " << e.what() << std::endl;
        }
        // std::cerr << "Initialization error: " << e.what() << std::endl;
        g_context.reset();
        return 1;
    } catch (...) {
        std::ofstream logFile("C:\\Users\\samue\\.gemini\\tmp\\gnuspeech_error.log", std::ios::app);
        if (logFile) {
             logFile << "Unknown initialization error" << std::endl;
        }
        // std::cerr << "Unknown initialization error" << std::endl;
        g_context.reset();
        return 1;
    }
}

GS_EXPORT int gnuspeech_synthesize(const char* text, short** outBuffer, int* outSampleCount, int* outSampleRate, int** outIndexBuffer, int* outIndexCount) {
    if (!g_context) return 1;

#ifdef _WIN32
    __try {
#endif
        std::lock_guard<std::mutex> lock(g_mutex);
        if (!g_context) return 1;

        try {
            std::string phoneticString = g_context->textParser->parseText(text);
            
            std::stringstream trmParamStream;
            g_context->controller->synthesizePhoneticString(*g_context->phoneticStringParser, phoneticString.c_str(), trmParamStream);
            
            g_context->tube->synthesizeToBuffer(trmParamStream);
            
            const auto& data = g_context->tube->outputData();
            
            // Convert to PCM
            g_context->pcmBuffer.resize(data.size());
            for (size_t i = 0; i < data.size(); ++i) {
                float s = data[i];
                int val = static_cast<int>(s * 32767.0f);
                if (val > 32767) val = 32767;
                else if (val < -32768) val = -32768;
                g_context->pcmBuffer[i] = static_cast<short>(val);
            }
            
            *outBuffer = g_context->pcmBuffer.data();
            *outSampleCount = static_cast<int>(g_context->pcmBuffer.size());
            *outSampleRate = static_cast<int>(g_context->tube->outputRate());

            // Process Indexes
            const auto& rawIndexes = g_context->controller->eventList().indexMap();
            g_context->indexBuffer.clear();
            
            double controlRate = g_context->controller->trmControlModelConfiguration().controlRate;
            double outputRate = *outSampleRate;
            
            for (const auto& pair : rawIndexes) {
                int time = pair.first;
                int id = pair.second;
                
                // 1 frame = 4 time units
                // 1 frame = 1/controlRate seconds
                double seconds = (time / 4.0) / controlRate;
                int sampleOffset = static_cast<int>(seconds * outputRate);
                
                g_context->indexBuffer.push_back(sampleOffset);
                g_context->indexBuffer.push_back(id);
            }
            
            *outIndexBuffer = g_context->indexBuffer.data();
            *outIndexCount = static_cast<int>(rawIndexes.size());

            return 0;
        } catch (const std::exception& e) {
            std::ofstream logFile("C:\\Users\\samue\\.gemini\\tmp\\gnuspeech_error.log", std::ios::app);
            if (logFile) {
                logFile << "Synthesis error: " << e.what() << std::endl;
            }
            return 1;
        } catch (...) {
            std::ofstream logFile("C:\\Users\\samue\\.gemini\\tmp\\gnuspeech_error.log", std::ios::app);
            if (logFile) {
                 logFile << "Unknown synthesis error" << std::endl;
            }
            return 1;
        }
#ifdef _WIN32
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        std::ofstream logFile("C:\\Users\\samue\\.gemini\\tmp\\gnuspeech_error.log", std::ios::app);
        if (logFile) {
            logFile << "Synthesis SEH exception" << std::endl;
        }
        return 1;
    }
#endif
}

GS_EXPORT int gnuspeech_set_voice(const char* voiceName) {
    if (!g_context || !voiceName) return 1;
    try {
        std::lock_guard<std::mutex> lock(g_mutex);
        if (!g_context) return 1;
        g_context->controller->setVoiceName(voiceName);
        return 0;
    } catch (const std::exception& e) {
        std::ofstream logFile("C:\\Users\\samue\\.gemini\\tmp\\gnuspeech_error.log", std::ios::app);
        if (logFile) {
            logFile << "Set voice error: " << e.what() << std::endl;
        }
        return 1;
    } catch (...) {
        std::ofstream logFile("C:\\Users\\samue\\.gemini\\tmp\\gnuspeech_error.log", std::ios::app);
        if (logFile) {
            logFile << "Unknown set voice error" << std::endl;
        }
        return 1;
    }
}

GS_EXPORT int gnuspeech_set_rate(double tempo) {
    if (!g_context) return 1;
    try {
        std::lock_guard<std::mutex> lock(g_mutex);
        if (!g_context) return 1;
        g_context->controller->setTempo(tempo);
        return 0;
    } catch (const std::exception& e) {
        std::ofstream logFile("C:\\Users\\samue\\.gemini\\tmp\\gnuspeech_error.log", std::ios::app);
        if (logFile) {
            logFile << "Set rate error: " << e.what() << std::endl;
        }
        return 1;
    } catch (...) {
        std::ofstream logFile("C:\\Users\\samue\\.gemini\\tmp\\gnuspeech_error.log", std::ios::app);
        if (logFile) {
            logFile << "Unknown set rate error" << std::endl;
        }
        return 1;
    }
}

GS_EXPORT int gnuspeech_set_pitch(double pitchOffset) {
    if (!g_context) return 1;
    try {
        std::lock_guard<std::mutex> lock(g_mutex);
        if (!g_context) return 1;
        g_context->controller->setPitchOffset(pitchOffset);
        return 0;
    } catch (const std::exception& e) {
        std::ofstream logFile("C:\\Users\\samue\\.gemini\\tmp\\gnuspeech_error.log", std::ios::app);
        if (logFile) {
            logFile << "Set pitch error: " << e.what() << std::endl;
        }
        return 1;
    } catch (...) {
        std::ofstream logFile("C:\\Users\\samue\\.gemini\\tmp\\gnuspeech_error.log", std::ios::app);
        if (logFile) {
            logFile << "Unknown set pitch error" << std::endl;
        }
        return 1;
    }
}

GS_EXPORT int gnuspeech_set_volume(double volume) {
    if (!g_context) return 1;
    try {
        std::lock_guard<std::mutex> lock(g_mutex);
        if (!g_context) return 1;
        g_context->controller->setVolume(volume);
        return 0;
    } catch (const std::exception& e) {
        std::ofstream logFile("C:\\Users\\samue\\.gemini\\tmp\\gnuspeech_error.log", std::ios::app);
        if (logFile) {
            logFile << "Set volume error: " << e.what() << std::endl;
        }
        return 1;
    } catch (...) {
        std::ofstream logFile("C:\\Users\\samue\\.gemini\\tmp\\gnuspeech_error.log", std::ios::app);
        if (logFile) {
            logFile << "Unknown set volume error" << std::endl;
        }
        return 1;
    }
}

GS_EXPORT void gnuspeech_shutdown() {
    std::lock_guard<std::mutex> lock(g_mutex);
    g_context.reset();
}

}
