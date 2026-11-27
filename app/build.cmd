@echo off
rem Build Kenwood CD Changer Manager with the C# compiler built into Windows (.NET Framework 4.x).
rem No SDK or install needed. Produces KenwoodCdManager.exe (x64).
cd /d "%~dp0"
set "CSC=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
if not exist "%CSC%" (
  echo Could not find the .NET Framework C# compiler. Install .NET Framework 4.x.
  exit /b 1
)
"%CSC%" /nologo /target:winexe /platform:x64 /optimize+ ^
  /out:KenwoodCdManager.exe ^
  /r:System.dll /r:System.Core.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll /r:System.Web.Extensions.dll ^
  Program.cs
if errorlevel 1 (echo. & echo BUILD FAILED & exit /b 1)
echo. & echo BUILD OK -^> KenwoodCdManager.exe
exit /b 0
