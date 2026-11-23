// Carries the built app: SECOND_SELF_APP_DIR names the folder holding second-self.exe
// and WebView2Loader.dll (scripts/desktop.sh sets it). Without it (tests on another
// system) empty stand-ins are carried. On Windows targets: the icon, version details and
// a manifest that runs it as the person (never elevated: no administrator prompt), with
// the system's own current controls, sharp at every display scale.
use std::path::PathBuf;

fn main() {
    let out = PathBuf::from(std::env::var("OUT_DIR").unwrap());
    println!("cargo:rerun-if-env-changed=SECOND_SELF_APP_DIR");
    println!("cargo:rerun-if-env-changed=SECOND_SELF_VERSION");
    let from = std::env::var_os("SECOND_SELF_APP_DIR").map(PathBuf::from);
    for name in ["second-self.exe", "WebView2Loader.dll"] {
        match &from {
            Some(dir) => {
                let src = dir.join(name);
                println!("cargo:rerun-if-changed={}", src.display());
                std::fs::copy(&src, out.join(name)).unwrap_or_else(|e| panic!("{}: {e}", src.display()));
            }
            None => std::fs::write(out.join(name), b"").unwrap(),
        }
    }
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows") {
        let version = std::env::var("SECOND_SELF_VERSION").unwrap_or_else(|_| env!("CARGO_PKG_VERSION").into());
        let mut res = tauri_winres::WindowsResource::new();
        res.set_icon("../src-tauri/icons/icon.ico")
            .set("ProductName", "second-self")
            .set("FileDescription", "second-self setup")
            .set("ProductVersion", &version)
            .set("CompanyName", "second-self")
            .set("LegalCopyright", "")
            .set_manifest(MANIFEST);
        res.compile().expect("resources");
    }
}

const MANIFEST: &str = r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <assemblyIdentity type="win32" name="second-self.setup" version="0.1.0.0" processorArchitecture="amd64"/>
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security><requestedPrivileges><requestedExecutionLevel level="asInvoker" uiAccess="false"/></requestedPrivileges></security>
  </trustInfo>
  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1">
    <application><supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/></application>
  </compatibility>
  <dependency><dependentAssembly>
    <assemblyIdentity type="win32" name="Microsoft.Windows.Common-Controls" version="6.0.0.0" processorArchitecture="*" publicKeyToken="6595b64144ccf1df" language="*"/>
  </dependentAssembly></dependency>
  <application xmlns="urn:schemas-microsoft-com:asm.v3"><windowsSettings>
    <dpiAware xmlns="http://schemas.microsoft.com/SMI/2005/WindowsSettings">true/pm</dpiAware>
    <dpiAwareness xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">PerMonitorV2, PerMonitor</dpiAwareness>
  </windowsSettings></application>
</assembly>"#;
