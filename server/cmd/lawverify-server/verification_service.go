package main

import (
	"bufio"
	"context"
	"errors"
	"log"
	"os"
	"strconv"
	"strings"
	"time"
)

type verificationService struct {
	directory string
	process   *verificationProcess
}

type verificationProcess struct {
	shutdown context.CancelFunc
	ready    chan int
	done     chan struct{}
	port     int
}

func (s *verificationService) start(ctx context.Context) error {
	ctx, cancel := context.WithCancel(ctx)
	python := worker{dir: s.directory}
	command, err := python.pythonCommand(ctx, `import runpy; runpy.run_path('lawverify_service.py', run_name='__main__')`)
	if err != nil {
		cancel()
		return err
	}
	command.Env = append(command.Env, "DOCLING_DEVICE=cpu", "OMP_NUM_THREADS=2", "MKL_NUM_THREADS=2")
	for _, model := range []struct{ from, to string }{
		{"LAWVERIFY_E5_MODEL_DIR", "DOCLING_WEB_EMBEDDING_DIR"},
		{"LAWVERIFY_OCR_MODEL_DIR", "DOCLING_WEB_OCR_ARTIFACTS_DIR"},
	} {
		if path := os.Getenv(model.from); path != "" {
			command.Env = append(command.Env, model.to+"="+path)
		}
	}
	command.Stderr = os.Stderr
	input, err := command.StdinPipe()
	if err != nil {
		cancel()
		return err
	}
	output, err := command.StdoutPipe()
	if err == nil {
		err = command.Start()
	}
	if err != nil {
		_ = input.Close()
		if output != nil {
			_ = output.Close()
		}
		cancel()
		return err
	}
	process := &verificationProcess{shutdown: cancel, ready: make(chan int, 1), done: make(chan struct{})}
	s.process = process
	go func() {
		defer close(process.done)
		defer cancel()
		// Python 只在监听成功后向 stdout 输出一行端口号。
		raw, err := bufio.NewReaderSize(output, 16).ReadSlice('\n')
		port, parseErr := strconv.Atoi(strings.TrimSpace(string(raw)))
		if err == nil && parseErr == nil && port > 0 && port <= 65535 {
			log.Printf("文书核验服务已就绪: PID %d, 127.0.0.1:%d", command.Process.Pid, port)
			process.ready <- port
		} else {
			cancel()
		}
		if err := command.Wait(); err != nil && ctx.Err() == nil {
			log.Printf("文书核验服务退出: %v", err)
		}
	}()
	return nil
}

func (s *verificationService) stop() {
	if s.process != nil {
		s.process.shutdown()
		<-s.process.done
		s.process = nil
	}
}

func (s *verificationService) address(ctx context.Context) (string, error) {
	if s.process != nil {
		select {
		case <-s.process.done:
			s.process = nil
		default:
		}
	}
	if s.process == nil {
		if err := s.start(ctx); err != nil {
			log.Printf("启动文书核验服务: %v", err)
			return "", errors.New("无法启动随包 Docling 服务，请检查免安装目录是否完整。")
		}
	}
	process := s.process
	if process.port == 0 {
		timer := time.NewTimer(45 * time.Second)
		defer timer.Stop()
		select {
		case process.port = <-process.ready:
		case <-process.done:
			return "", errors.New("随包 Docling 服务启动失败，请检查运行资源后重试。")
		case <-timer.C:
			s.stop()
			return "", errors.New("随包 Docling 服务启动超时，请重试。")
		case <-ctx.Done():
			return "", ctx.Err()
		}
	}
	return "http://127.0.0.1:" + strconv.Itoa(process.port), nil
}
