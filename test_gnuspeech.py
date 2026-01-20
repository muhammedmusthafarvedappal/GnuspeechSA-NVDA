import os
import ctypes
from ctypes import POINTER, c_float, c_int, c_char_p
import sys

def test_gnuspeech():
    # Paths
    base_dir = os.path.dirname(os.path.abspath(__file__))
    dll_path = os.path.join(base_dir, "nvda_addon", "synthDrivers", "gnuspeechsa.dll")
    data_dir = os.path.join(base_dir, "nvda_addon", "synthDrivers", "data", "en")

    print(f"DLL Path: {dll_path}")
    print(f"Data Dir: {data_dir}")

    if not os.path.exists(dll_path):
        print("Error: DLL not found.")
        return
    if not os.path.exists(data_dir):
        print("Error: Data directory not found.")
        return

    # Load DLL
    try:
        # Check if MSVC runtime is an issue by trying to load it?
        # Usually python handles it.
        _gnuspeech = ctypes.cdll.LoadLibrary(dll_path)
    except Exception as e:
        print(f"Error loading DLL: {e}")
        return

    # Setup function signatures
    try:
        _gnuspeech.gnuspeech_initialize.argtypes = [c_char_p]
        _gnuspeech.gnuspeech_initialize.restype = c_int

        _gnuspeech.gnuspeech_synthesize.argtypes = [c_char_p, POINTER(POINTER(c_float)), POINTER(c_int), POINTER(c_int)]
        _gnuspeech.gnuspeech_synthesize.restype = c_int

        _gnuspeech.gnuspeech_shutdown.argtypes = []
        _gnuspeech.gnuspeech_shutdown.restype = None
    except Exception as e:
        print(f"Error setting up function signatures: {e}")
        return

    # Initialize
    print("Initializing...")
    try:
        # Encode path to utf-8 (which ends up being just ascii bytes if path is simple)
        res = _gnuspeech.gnuspeech_initialize(data_dir.encode('utf-8'))
        if res != 0:
            print(f"Initialization failed with code: {res}")
            # Check log file if possible
            log_path = r"C:\Users\samue\.gemini\tmp\gnuspeech_error.log"
            if os.path.exists(log_path):
                print("Log file content:")
                with open(log_path, 'r') as f:
                    print(f.read())
            else:
                print("Log file not found.")
            return
    except Exception as e:
        print(f"Exception during initialization: {e}")
        return

    print("Initialization successful.")

    # Synthesize
    print("Synthesizing 'Hello world'...")
    output_buffer = POINTER(c_float)()
    output_sample_count = c_int(0)
    output_sample_rate = c_int(0)

    try:
        text = "Hello world."
        res = _gnuspeech.gnuspeech_synthesize(
            text.encode('utf-8'),
            ctypes.byref(output_buffer),
            ctypes.byref(output_sample_count),
            ctypes.byref(output_sample_rate)
        )
        
        if res != 0:
            print(f"Synthesis failed with code: {res}")
        else:
            print(f"Synthesis successful.")
            print(f"Sample Rate: {output_sample_rate.value}")
            print(f"Sample Count: {output_sample_count.value}")
            
    except Exception as e:
        print(f"Exception during synthesis: {e}")

    # Shutdown
    _gnuspeech.gnuspeech_shutdown()
    print("Shutdown complete.")

if __name__ == "__main__":
    test_gnuspeech()
