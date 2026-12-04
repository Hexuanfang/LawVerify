use std::fs::{self, File};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

const ITERATIONS: u32 = 180_000_000;
static SAVES: AtomicUsize = AtomicUsize::new(0);

fn checksum(mut value: u32) -> u32 {
    for _ in 0..ITERATIONS {
        value ^= value << 13;
        value ^= value >> 17;
        value ^= value << 5;
    }
    value
}

fn serve(stream: TcpStream, root: &Path, output: &Path) -> std::io::Result<()> {
    stream.set_read_timeout(Some(Duration::from_secs(12)))?;
    let mut reader = BufReader::new(stream);
    let mut line = String::new();
    reader.read_line(&mut line)?;
    let parts: Vec<_> = line.split_whitespace().collect();
    if parts.len() != 3 { return Ok(()); }
    let (method, path) = (parts[0].to_owned(), parts[1].to_owned());
    let mut length = 0;
    loop {
        line.clear();
        if reader.read_line(&mut line)? == 0 || line == "\r\n" { break; }
        if let Some((key, value)) = line.split_once(':') {
            if key.eq_ignore_ascii_case("content-length") {
                length = value.trim().parse().unwrap_or(0);
            }
        }
    }
    if length > 1024 * 1024 { return Ok(()); }
    let mut body = vec![0; length];
    reader.read_exact(&mut body)?;
    let (status, mime, response) = match (method.as_str(), path.as_str()) {
        ("GET", "/") => ("200 OK", "text/html; charset=utf-8", fs::read(root.join("index.html"))?),
        ("GET", "/fixture.docx") => ("200 OK", "application/octet-stream", fs::read(root.join("fixture.docx"))?),
        ("GET", "/ping") => ("200 OK", "text/plain", b"ready".to_vec()),
        ("POST", "/save") => {
            let id = SAVES.fetch_add(1, Ordering::Relaxed);
            let mut file = File::create(output.join(format!("save-{id}.bin")))?;
            file.write_all(&body)?;
            file.sync_all()?;
            ("200 OK", "text/plain", b"ok".to_vec())
        }
        ("GET", "/cpu/1") => ("200 OK", "text/plain", checksum(1).to_string().into_bytes()),
        ("GET", "/cpu/2") => ("200 OK", "text/plain", checksum(2).to_string().into_bytes()),
        ("POST", "/result") => {
            fs::write(output.join("browser.tmp"), body)?;
            fs::rename(output.join("browser.tmp"), output.join("browser.json"))?;
            ("200 OK", "text/plain", b"ok".to_vec())
        }
        _ => ("404 Not Found", "text/plain", Vec::new()),
    };
    let client = reader.get_mut();
    write!(client, "HTTP/1.1 {status}\r\nConnection: close\r\nCache-Control: no-store\r\nContent-Type: {mime}\r\nContent-Length: {}\r\n\r\n", response.len())?;
    client.write_all(&response)
}

fn main() -> std::io::Result<()> {
    let args: Vec<PathBuf> = std::env::args_os().skip(1).map(PathBuf::from).collect();
    assert_eq!(args.len(), 2);
    let listener = TcpListener::bind("127.0.0.1:38087")?;
    println!("ready {}", std::process::id());
    for socket in listener.incoming() {
        let stream = socket?;
        let root = args[0].clone();
        let output = args[1].clone();
        std::thread::spawn(move || {
            if let Err(error) = serve(stream, &root, &output) { eprintln!("request: {error}"); }
        });
    }
    Ok(())
}
