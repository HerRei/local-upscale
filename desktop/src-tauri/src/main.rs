#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    #[cfg(windows)]
    {
        #[link(name = "kernel32")]
        extern "system" {
            fn SetErrorMode(mode: u32) -> u32;
        }
        // Suppress modal Win32 loader popups (for example missing optional OpenCL 3.0
        // symbols on Windows 10) for the host and the worker processes it spawns.
        const SEM_FAILCRITICALERRORS: u32 = 0x0001;
        const SEM_NOOPENFILEERRORBOX: u32 = 0x8000;
        let bits = SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX;
        unsafe {
            let previous = SetErrorMode(bits);
            SetErrorMode(previous | bits);
        }
    }
    localsr_next_lib::run();
}
