package main

import (
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"time"

	"github.com/wailsapp/wails/v3/pkg/application"
)

func main() {
	if len(os.Args) != 2 {
		panic("expected benchmark output directory")
	}
	output := os.Args[1]
	app := application.New(application.Options{
		Name: "LawVerify MVP Benchmark",
		Windows: application.WindowsOptions{
			WebviewUserDataPath: filepath.Join(output, "wails-profile"),
		},
	})
	app.Window.NewWithOptions(application.WebviewWindowOptions{
		Title: "LawVerify MVP Benchmark", Width: 1440, Height: 901,
		URL: "http://127.0.0.1:38087/",
	})
	if err := os.WriteFile(filepath.Join(output, "runtime.txt"),
		[]byte(fmt.Sprintf("Wails 3.1.0 / %s / system WebView2", runtime.Version())), 0600); err != nil {
		panic(err)
	}
	go func() {
		for range time.NewTicker(150 * time.Millisecond).C {
			if _, err := os.Stat(filepath.Join(output, "probe-done")); err == nil {
				app.Quit()
				return
			}
		}
	}()
	if err := app.Run(); err != nil {
		_ = os.WriteFile(filepath.Join(output, "host-error.txt"), []byte(err.Error()), 0600)
		os.Exit(1)
	}
}
