!macro NSIS_HOOK_POSTINSTALL
  DetailPrint "Preparing Tracer"
  nsExec::ExecToLog /TIMEOUT=240000 '"$INSTDIR\payload\python\python.exe" -X utf8 "$INSTDIR\payload\app\launcher.py" --data "$LOCALAPPDATA\org.tracer.desktop" --rehearse'
  Pop $0
!macroend
