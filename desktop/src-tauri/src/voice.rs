//! One spoken line through the system's own speech recognition (Windows). The Windows
//! web view has no speech recognition of its own, so the page asks for this instead.
//! Errors come back as one word the page turns into a plain line:
//! `privacy` (online speech recognition is off), `microphone` (not allowed for desktop
//! apps), `no_microphone`, `unsupported`, or `failed`.

#[cfg(windows)]
mod imp {
    use std::sync::Mutex;
    use windows_future::IAsyncOperation;
    use windows::Media::SpeechRecognition::{SpeechRecognitionResult, SpeechRecognitionResultStatus, SpeechRecognizer};
    use windows::Win32::System::Com::{CoInitializeEx, COINIT_MULTITHREADED};

    static LISTENING: Mutex<Option<IAsyncOperation<SpeechRecognitionResult>>> = Mutex::new(None);

    // HRESULTs the system gives for these cases
    const PRIVACY_NOT_ACCEPTED: i32 = 0x8004_5509_u32 as i32;
    const ACCESS_DENIED: i32 = 0x8007_0005_u32 as i32;
    const NO_AUDIO: i32 = 0x8004_503A_u32 as i32;

    fn word(e: &windows::core::Error) -> String {
        match e.code().0 {
            PRIVACY_NOT_ACCEPTED => "privacy",
            ACCESS_DENIED => "microphone",
            NO_AUDIO => "no_microphone",
            _ => "failed",
        }
        .into()
    }

    pub fn listen() -> Result<String, String> {
        unsafe {
            let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
        }
        let rec = SpeechRecognizer::new().map_err(|e| word(&e))?;
        let compiled = rec.CompileConstraintsAsync().and_then(|op| op.join()).map_err(|e| word(&e))?;
        if compiled.Status().map_err(|e| word(&e))? != SpeechRecognitionResultStatus::Success {
            return Err("privacy".into());
        }
        let op = rec.RecognizeAsync().map_err(|e| word(&e))?;
        *super::lock(&LISTENING) = Some(op.clone());
        let result = op.join();
        super::lock(&LISTENING).take();
        let result = match result {
            Ok(r) => r,
            Err(_) if op.Status().map(|s| s.0 == 2).unwrap_or(false) => return Ok(String::new()), // stopped
            Err(e) => return Err(word(&e)),
        };
        match result.Status().map_err(|e| word(&e))? {
            SpeechRecognitionResultStatus::Success => Ok(result.Text().map(|t| t.to_string()).unwrap_or_default()),
            SpeechRecognitionResultStatus::MicrophoneUnavailable => Err("no_microphone".into()),
            SpeechRecognitionResultStatus::UserCanceled | SpeechRecognitionResultStatus::TimeoutExceeded => Ok(String::new()),
            _ => Ok(String::new()),
        }
    }

    pub fn stop() {
        if let Some(op) = super::lock(&LISTENING).take() {
            let _ = op.Cancel();
        }
    }
}

#[cfg(not(windows))]
mod imp {
    pub fn listen() -> Result<String, String> {
        Err("unsupported".into())
    }
    pub fn stop() {}
}

#[cfg(windows)]
fn lock<T>(m: &std::sync::Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

pub fn listen() -> Result<String, String> {
    imp::listen()
}

pub fn stop() {
    imp::stop()
}
