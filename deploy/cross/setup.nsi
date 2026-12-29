Unicode true
RequestExecutionLevel user
ManifestDPIAware true
SetCompressor /SOLID lzma
SetCompressorDictSize 32
Name "Auto Magic ${VERSION}"
OutFile "${OUTPUT}/AutoMagic_Setup.exe"
InstallDir "$LOCALAPPDATA\Programs\AutoMagic"
BrandingText "Auto Magic   /   Windows x64"
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "Auto Magic"
VIAddVersionKey "CompanyName" "Auto Magic"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "FileDescription" "Auto Magic Windows Setup"
VIAddVersionKey "LegalCopyright" "Auto Magic"
!include "MUI2.nsh"
!include "x64.nsh"
!include "LogicLib.nsh"
!include "Win\COM.nsh"
!include "Win\Propkey.nsh"

!define PRODUCT_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\AutoMagic"
!define MUI_ICON "${WORK}/AutoMagic.ico"
!define MUI_UNICON "${WORK}/AutoMagic.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "安装 Auto Magic"
!define MUI_WELCOMEPAGE_TEXT "为当前用户安装 Windows x64 客户端，并创建桌面与开始菜单快捷方式。$\r$\n$\r$\n安装包已包含 Python 和所需组件。打开浏览器环境前，请在本机安装并登录 Hubstudio。"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\AutoMagic.exe"
!define MUI_FINISHPAGE_RUN_TEXT "启动 Auto Magic"
!insertmacro MUI_PAGE_FINISH
!define MUI_UNCONFIRMPAGE_TEXT_TOP "请先退出 Auto Magic。卸载将删除程序和快捷方式，保留当前用户的设备资料与本地数据。"
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

; Use the fixed launcher for both the shortcut and its icon. Associate the
; shortcut with the versioned window through System.AppUserModel.ID.
!macro AutoMagicShortcut folder
    CreateShortcut "${folder}\Auto Magic.lnk" "$INSTDIR\AutoMagic.exe" "" "$INSTDIR\AutoMagic.exe" 0
    System::Call 'shell32::SHGetPropertyStoreFromParsingName(w "${folder}\Auto Magic.lnk", p 0, i 2, g "${IID_IPropertyStore}", *p .r0) i.r1'
    ${If} $1 = 0
    ${AndIf} $0 P<> 0
        System::Call '*${SYSSTRUCT_PROPERTYKEY}(${PKEY_AppUserModel_ID})p.r2'
        System::Call '*(&w128 "${APPID}")p.r3'
        System::Call '*${SYSSTRUCT_PROPVARIANT}(${VT_LPWSTR},,p r3)p.r4'
        ${IPropertyStore::SetValue} $0 '($2,$4).r1'
        ${If} $1 = 0
            ${IPropertyStore::Commit} $0 ""
        ${EndIf}
        ${IUnknown::Release} $0 ""
        System::Free $4
        System::Free $3
        System::Free $2
    ${EndIf}
!macroend

Function .onInit
    StrCpy $INSTDIR "$LOCALAPPDATA\Programs\AutoMagic"
    ${IfNot} ${RunningX64}
        MessageBox MB_OK|MB_ICONSTOP "此程序需要 64 位 Windows。" /SD IDOK
        SetErrorLevel 2
        Abort
    ${EndIf}
    IfFileExists "$INSTDIR\current.json" 0 done
        MessageBox MB_OK|MB_ICONINFORMATION "此用户已安装 Auto Magic。请打开软件检查更新，或先卸载旧程序再重新安装。卸载会保留个人数据。" /SD IDOK
        SetErrorLevel 3
        Abort
    done:
FunctionEnd

Section "Auto Magic"
    SetShellVarContext current
    SetOutPath "$INSTDIR"
    File /r /x current.json "${WORK}/install/*"
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    !insertmacro AutoMagicShortcut "$DESKTOP"
    !insertmacro AutoMagicShortcut "$SMPROGRAMS"
    WriteRegStr HKCU "${PRODUCT_KEY}" "DisplayName" "Auto Magic"
    WriteRegStr HKCU "${PRODUCT_KEY}" "DisplayIcon" "$INSTDIR\AutoMagic.exe"
    WriteRegStr HKCU "${PRODUCT_KEY}" "Publisher" "Auto Magic"
    WriteRegStr HKCU "${PRODUCT_KEY}" "DisplayVersion" "${VERSION}"
    WriteRegStr HKCU "${PRODUCT_KEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${PRODUCT_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegDWORD HKCU "${PRODUCT_KEY}" "NoModify" 1
    WriteRegDWORD HKCU "${PRODUCT_KEY}" "NoRepair" 1
    File "${WORK}/install/current.json"
SectionEnd

Section "Uninstall"
    SetShellVarContext current
    StrCpy $INSTDIR "$LOCALAPPDATA\Programs\AutoMagic"
    Delete "$DESKTOP\Auto Magic.lnk"
    Delete "$SMPROGRAMS\Auto Magic.lnk"
    DeleteRegKey HKCU "${PRODUCT_KEY}"
    RMDir /r "$INSTDIR\versions"
    RMDir /r "$INSTDIR\client"
    RMDir /r "$INSTDIR\contracts"
    RMDir /r "$INSTDIR\packages"
    !include "${WORK}/remove-runtime.nsh"
    Delete "$INSTDIR\Uninstall.exe"
    RMDir "$INSTDIR"
SectionEnd
