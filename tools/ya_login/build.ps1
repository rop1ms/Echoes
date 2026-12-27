param([string]$test="")
$d="$PSScriptRoot\..\..\app\ya_login"
& "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /utf8output /target:winexe /platform:x64 /optimize $(if($test){"/define:TEST"}else{"/warn:4"}) "/out:$(if($test){$test}else{"$d\EchoesYandexLogin.exe"})" "/r:$d\Microsoft.Web.WebView2.Core.dll" "/r:$d\Microsoft.Web.WebView2.WinForms.dll" /r:System.Windows.Forms.dll /r:System.Drawing.dll "$PSScriptRoot\login.cs"
