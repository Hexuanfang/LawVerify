use std::io::{BufRead, BufReader, Write};
use std::net::TcpStream;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

fn epoch_ms() -> u128 {
    SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_millis()
}

fn call(io: &mut BufReader<TcpStream>, line: &mut String, id: u32, fields: &str) -> u128 {
    let request = format!("{{\"id\":{id},{fields}}}\n");
    let start = Instant::now();
    io.get_mut().write_all(request.as_bytes()).unwrap();
    line.clear();
    assert!(io.read_line(line).unwrap() > 0, "worker closed the connection");
    let duration = start.elapsed().as_nanos();
    assert!(line.starts_with(&format!("{{\"id\":{id},\"ok\":true,")), "worker response: {}", line);
    duration
}

fn ping(io: &mut BufReader<TcpStream>, line: &mut String, pad: u32, id: &mut u32, count: usize) {
    let fields = format!("\"action\":\"noop\",\"pad\":{pad}");
    let mut samples = Vec::with_capacity(count);
    for i in 0..count + 200 {
        *id += 1;
        let elapsed = call(io, line, *id, &fields);
        if i >= 200 {
            samples.push(elapsed);
        }
    }
    println!("{{\"metric\":\"noop\",\"pad\":{pad},\"samplesNs\":{samples:?}}}");
}

fn main() {
    let address = std::env::args().nth(1).expect("missing loopback address");
    assert!(address.starts_with("127.0.0.1:"));
    let socket = TcpStream::connect(address).unwrap();
    socket.set_nodelay(true).unwrap();
    socket.set_read_timeout(Some(Duration::from_secs(180))).unwrap();
    let mut io = BufReader::with_capacity(8192, socket);
    let mut line = String::with_capacity(16_384);
    let mut id = 0;
    if let Some(mode) = std::env::args().nth(2) {
        assert_eq!(mode, "--noop");
        id += 1;
        call(&mut io, &mut line, id, r#""action":"noop","pad":0"#);
        let pid: u32 = line.split_once(r#""pid":"#).unwrap().1.split(',').next().unwrap().parse().unwrap();
        println!(r#"{{"clock":"Instant","workerPid":{pid}}}"#);
        ping(&mut io, &mut line, 0, &mut id, 4000);
        ping(&mut io, &mut line, 4096, &mut id, 4000);
        return;
    }
    ping(&mut io, &mut line, 0, &mut id, 2000);
    ping(&mut io, &mut line, 4096, &mut id, 2000);

    let mut jobs = Vec::with_capacity(8);
    let mut durations = Vec::with_capacity(8);
    let batch_started = epoch_ms();
    let start = Instant::now();
    for index in 0..8 {
        id += 1;
        let fields = format!("\"action\":\"ocr\",\"sample\":{index}");
        durations.push(call(&mut io, &mut line, id, &fields));
        jobs.push(line.trim().to_owned());
    }
    let duration = start.elapsed().as_nanos();
    let batch_finished = epoch_ms();
    println!(
        "{{\"metric\":\"batch\",\"startedMs\":{batch_started},\"finishedMs\":{batch_finished},\"wallNs\":{duration},\"requestsNs\":{durations:?},\"jobs\":[{}]}}",
        jobs.join(",")
    );
    std::thread::sleep(Duration::from_millis(250));
}
