package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"strconv"
	"strings"
	"syscall"
	"unsafe"
	"time"
)

var timer = syscall.NewLazyDLL("kernel32.dll")
var counter = timer.NewProc("QueryPerformanceCounter")
var frequency = readTimer(timer.NewProc("QueryPerformanceFrequency"))

func readTimer(proc *syscall.LazyProc) int64 {
	var value int64
	ok, _, err := proc.Call(uintptr(unsafe.Pointer(&value)))
	if ok == 0 { panic(err) }
	return value
}

type client struct {
	conn *net.TCPConn
	reader *bufio.Reader
	id int
}

func (c *client) call(fields string) (json.RawMessage, int64) {
	c.id++
	id := strconv.Itoa(c.id)
	request := "{\"id\":" + id + "," + fields + "}\n"
	start := readTimer(counter)
	if _, err := c.conn.Write([]byte(request)); err != nil { panic(err) }
	line, err := c.reader.ReadBytes('\n')
	if err != nil { panic(err) }
	duration := (readTimer(counter) - start) * 1_000_000_000 / frequency
	if !strings.HasPrefix(string(line), "{\"id\":"+id+",\"ok\":true,") {
		panic(fmt.Sprintf("worker response: %s", line))
	}
	return json.RawMessage(line[:len(line)-1]), duration
}

func printResult(value any) {
	if err := json.NewEncoder(os.Stdout).Encode(value); err != nil { panic(err) }
}

func (c *client) ping(pad, count int) {
	fields := fmt.Sprintf("\"action\":\"noop\",\"pad\":%d",pad)
	samples := make([]int64, 0, count)
	for i := 0; i < count + 200; i++ {
		_, duration := c.call(fields)
		if i >= 200 { samples = append(samples, duration) }
	}
	printResult(map[string]any{"metric": "noop", "pad": pad, "samplesNs": samples})
}

func main() {
	if (len(os.Args) != 2 && len(os.Args) != 3) || !strings.HasPrefix(os.Args[1], "127.0.0.1:") { panic("missing loopback address") }
	socket, err := net.Dial("tcp", os.Args[1])
	if err != nil { panic(err) }
	defer socket.Close()
	conn := socket.(*net.TCPConn)
	if err := conn.SetNoDelay(true); err != nil { panic(err) }
	c := &client{conn: conn, reader: bufio.NewReaderSize(conn, 8192)}
	if len(os.Args) == 3 {
		if os.Args[2] != "--noop" { panic("unknown mode") }
		hello, _ := c.call("\"action\":\"noop\",\"pad\":0")
		var identity struct { PID int `json:"pid"` }
		if err := json.Unmarshal(hello, &identity); err != nil || identity.PID <= 0 { panic("missing worker identity") }
		printResult(map[string]any{"clock": "QueryPerformanceCounter", "workerPid": identity.PID})
		c.ping(0, 4000)
		c.ping(4096, 4000)
		return
	}
	c.ping(0, 2000)
	c.ping(4096, 2000)

	jobs := make([]json.RawMessage, 0, 8)
	durations := make([]int64, 0, 8)
	start := time.Now()
	for index := 0; index < 8; index++ {
		if err := conn.SetReadDeadline(time.Now().Add(180 * time.Second)); err != nil { panic(err) }
		line, duration := c.call(fmt.Sprintf("\"action\":\"ocr\",\"sample\":%d", index))
		jobs = append(jobs, line)
		durations = append(durations, duration)
	}
	duration := time.Since(start).Nanoseconds()
	printResult(map[string]any{"metric": "batch", "startedMs": start.UnixMilli(), "finishedMs": time.Now().UnixMilli(),
		"wallNs": duration, "requestsNs": durations, "jobs": jobs})
	time.Sleep(250*time.Millisecond)
}
