; The installer is the same signed file for everyone. The name it was downloaded with
; carries the workspace's tie ("... [<tie>].exe"); leave that name where the app reads
; it once, at first launch, and then removes it (src/tie.rs, src/lib.rs pending_tie).
!macro NSIS_HOOK_POSTINSTALL
  CreateDirectory "$LOCALAPPDATA\${BUNDLEID}"
  FileOpen $0 "$LOCALAPPDATA\${BUNDLEID}\installer-name.txt" w
  FileWrite $0 "$EXEFILE"
  FileClose $0
!macroend
