@echo off
setlocal
call "%LAWVERIFY_VCVARS%" %LAWVERIFY_MSVC_ARCH%
if errorlevel 1 exit /b 1
cl.exe /nologo /c /O2 /Zl /utf-8 /EHsc /std:c++17 /Fo"%LAWVERIFY_PICKER_OBJ%" native\picker.cpp
exit /b %errorlevel%
