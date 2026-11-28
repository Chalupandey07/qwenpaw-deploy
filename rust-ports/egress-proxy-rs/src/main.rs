//! Ultra-low-RAM pure-Rust sandbox egress proxy (parity with features/sandbox/egress_proxy.py).
//! Zero external crates (`std` only): HTTP/1.1 GET/POST forwarding + CONNECT TLS tunneling,
//! China-host deny BEFORE allowlist, private/loopback IPv4/IPv6 deny, 1 MB cap, 30s timeout.

use std::collections::HashSet;
use std::env;
use std::fs;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, Shutdown, TcpListener, TcpStream, ToSocketAddrs};
use std::path::PathBuf;
use std::thread;
use std::time::Duration;

const MAX_BODY_BYTES: usize = 1_000_000;
const TIMEOUT_SECS: u64 = 30;
const BUF_BYTES: usize = 65_536;

fn china_substrings() -> [&'static str; 11] {
    [
        concat!("model", "scope"),
        concat!("dash", "scope"),
        concat!("ali", "yuncs"),
        concat!("ali", "yun"),
        concat!("alibaba", "cloud"),
        concat!("alibaba-", "cloud"),
        concat!("tencent", "cloudapi"),
        concat!("my", "qcloud"),
        concat!("ali", "cdn"),
        concat!("bai", "du"),
        concat!("q", "wen"),
    ]
}

fn is_china_host(host: &str) -> bool {
    let h = host.to_ascii_lowercase();
    if h.ends_with(".cn") {
        return true;
    }
    china_substrings().iter().any(|part| h.contains(part))
}

fn is_private_v4(ip: Ipv4Addr) -> bool {
    ip.is_private()
        || ip.is_loopback()
        || ip.is_link_local()
        || ip.is_unspecified()
        || ip.is_multicast()
}

fn is_private_v6(ip: Ipv6Addr) -> bool {
    if let Some(v4) = ip.to_ipv4_mapped() {
        return is_private_v4(v4);
    }
    let seg = ip.segments();
    ip.is_loopback()
        || ip.is_unspecified()
        || ip.is_multicast()
        || (seg[0] & 0xfe00) == 0xfc00
        || (seg[0] & 0xffc0) == 0xfe80
}

fn is_private_host(host: &str) -> bool {
    let stripped = host.trim_start_matches('[').trim_end_matches(']');
    match stripped.parse::<IpAddr>() {
        Ok(IpAddr::V4(v4)) => is_private_v4(v4),
        Ok(IpAddr::V6(v6)) => is_private_v6(v6),
        Err(_) => false,
    }
}

fn check_host(host: &str, allowlist: &HashSet<String>) -> (bool, &'static str) {
    let clean = host.trim().trim_end_matches('.').to_ascii_lowercase();
    if clean.is_empty() {
        return (false, "bad_host");
    }
    if is_china_host(&clean) {
        return (false, "china_host");
    }
    if is_private_host(&clean) {
        return (false, "private_ip");
    }
    if !allowlist.contains(&clean) {
        return (false, "not_allowlisted");
    }
    (true, "allowed")
}

fn load_allowlist(path: &PathBuf) -> HashSet<String> {
    let mut set = HashSet::new();
    let Ok(raw) = fs::read_to_string(path) else {
        return set;
    };
    for line in raw.lines() {
        let h = line.trim().trim_end_matches('.').to_ascii_lowercase();
        if !h.is_empty() && !h.starts_with('#') {
            set.insert(h);
        }
    }
    set
}

fn write_json_deny(stream: &mut TcpStream, rule: &str) -> io::Result<()> {
    let body = format!("{{\"error\": \"egress_denied\", \"rule\": \"{rule}\"}}");
    let resp = format!(
        "HTTP/1.1 403 Forbidden\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
        body.len(),
        body
    );
    stream.write_all(resp.as_bytes())
}

fn write_text_error(stream: &mut TcpStream, status: u16, reason: &str, msg: &str) -> io::Result<()> {
    let resp = format!(
        "HTTP/1.1 {} {}\r\nContent-Type: text/plain\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
        status,
        reason,
        msg.len(),
        msg
    );
    stream.write_all(resp.as_bytes())
}

fn parse_http_url(target: &str) -> Option<(String, u16, String)> {
    let rest = target.strip_prefix("http://")?;
    let (authority, path) = match rest.find('/') {
        Some(idx) => (&rest[..idx], &rest[idx..]),
        None => (rest, "/"),
    };
    let authority = authority.rsplit('@').next().unwrap_or(authority);
    let (host, port) = if authority.starts_with('[') {
        let end = authority.find(']')?;
        let h = &authority[1..end];
        let p = authority[end + 1..]
            .strip_prefix(':')
            .and_then(|s| s.parse::<u16>().ok())
            .unwrap_or(80);
        (h.to_string(), p)
    } else if let Some((h, p_str)) = authority.rsplit_once(':') {
        let p = p_str.parse::<u16>().ok().unwrap_or(80);
        (h.to_string(), p)
    } else {
        (authority.to_string(), 80)
    };
    Some((host, port, path.to_string()))
}

fn parse_connect_host_port(target: &str) -> Option<(String, u16)> {
    if target.starts_with('[') {
        let end = target.find(']')?;
        let h = target[1..end].to_string();
        let p = target[end + 1..]
            .strip_prefix(':')
            .and_then(|s| s.parse::<u16>().ok())
            .unwrap_or(443);
        Some((h, p))
    } else if let Some((h, p_str)) = target.rsplit_once(':') {
        let p = p_str.parse::<u16>().ok().unwrap_or(443);
        Some((h.to_string(), p))
    } else {
        Some((target.to_string(), 443))
    }
}

fn connect_timeout(host: &str, port: u16) -> io::Result<TcpStream> {
    let timeout = Duration::from_secs(TIMEOUT_SECS);
    let addrs: Vec<_> = (host, port).to_socket_addrs()?.collect();
    let addr = addrs
        .into_iter()
        .next()
        .ok_or_else(|| io::Error::new(io::ErrorKind::AddrNotAvailable, "no resolved addr"))?;
    let s = TcpStream::connect_timeout(&addr, timeout)?;
    let _ = s.set_read_timeout(Some(timeout));
    let _ = s.set_write_timeout(Some(timeout));
    Ok(s)
}

fn pipe_bytes(mut src: TcpStream, mut dst: TcpStream) {
    let mut buf = vec![0u8; BUF_BYTES];
    while let Ok(n) = src.read(&mut buf) {
        if n == 0 {
            break;
        }
        if dst.write_all(&buf[..n]).is_err() {
            break;
        }
    }
    let _ = dst.shutdown(Shutdown::Write);
}

fn handle_client(stream: TcpStream, allowlist: &HashSet<String>) {
    let timeout = Duration::from_secs(TIMEOUT_SECS);
    let _ = stream.set_read_timeout(Some(timeout));
    let _ = stream.set_write_timeout(Some(timeout));

    let Ok(writer_clone) = stream.try_clone() else {
        return;
    };
    let mut reader = BufReader::new(stream);
    let mut writer = writer_clone;

    let mut req_line = String::new();
    if reader.read_line(&mut req_line).unwrap_or(0) == 0 {
        return;
    }
    let parts: Vec<&str> = req_line.trim_end().split_whitespace().collect();
    if parts.len() < 2 {
        return;
    }
    let method = parts[0].to_ascii_uppercase();
    let target = parts[1];

    let mut content_len: usize = 0;
    loop {
        let mut hline = String::new();
        let n = reader.read_line(&mut hline).unwrap_or(0);
        if n == 0 || hline == "\r\n" || hline == "\n" {
            break;
        }
        if let Some((k, v)) = hline.split_once(':') {
            if k.trim().eq_ignore_ascii_case("Content-Length") {
                content_len = v.trim().parse::<usize>().unwrap_or(0);
            }
        }
    }

    if matches!(method.as_str(), "PUT" | "DELETE" | "PATCH") {
        let _ = write_json_deny(&mut writer, "method_not_allowed");
        return;
    }

    if method == "CONNECT" {
        let Some((host, _port)) = parse_connect_host_port(target) else {
            let _ = write_json_deny(&mut writer, "bad_host");
            return;
        };
        let (allowed, rule) = check_host(&host, allowlist);
        if !allowed {
            let _ = write_json_deny(&mut writer, rule);
            return;
        }
        let Ok(upstream) = connect_timeout(&host, 443) else {
            let _ = write_text_error(&mut writer, 502, "Bad Gateway", "upstream connect failed");
            return;
        };
        if writer
            .write_all(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            .is_err()
        {
            return;
        }
        let _ = writer.flush();
        let client_read = reader.into_inner();
        let Ok(client_write) = writer.try_clone() else {
            return;
        };
        let Ok(up_read) = upstream.try_clone() else {
            return;
        };
        let up_write = upstream;
        let t1 = thread::spawn(move || pipe_bytes(client_read, up_write));
        pipe_bytes(up_read, client_write);
        let _ = t1.join();
        return;
    }

    if method != "GET" && method != "POST" {
        let _ = write_json_deny(&mut writer, "method_not_allowed");
        return;
    }

    let Some((host, port, path)) = parse_http_url(target) else {
        let _ = write_json_deny(&mut writer, "bad_host");
        return;
    };
    let (allowed, rule) = check_host(&host, allowlist);
    if !allowed {
        let _ = write_json_deny(&mut writer, rule);
        return;
    }

    let to_read = content_len.min(MAX_BODY_BYTES);
    let mut req_body = vec![0u8; to_read];
    if to_read > 0 && reader.read_exact(&mut req_body).is_err() {
        let _ = write_text_error(&mut writer, 400, "Bad Request", "truncated body");
        return;
    }

    let Ok(mut upstream) = connect_timeout(&host, port) else {
        let _ = write_text_error(&mut writer, 502, "Bad Gateway", "upstream error: ConnectError");
        return;
    };
    let mut head = format!(
        "{} {} HTTP/1.1\r\nHost: {}\r\nUser-Agent: QwenPaw-Sandbox-Egress-Proxy/1.0\r\nConnection: close\r\n",
        method, path, host
    );
    if !req_body.is_empty() {
        head.push_str(&format!("Content-Length: {}\r\n", req_body.len()));
    }
    head.push_str("\r\n");

    if upstream.write_all(head.as_bytes()).is_err()
        || (!req_body.is_empty() && upstream.write_all(&req_body).is_err())
    {
        let _ = write_text_error(&mut writer, 502, "Bad Gateway", "upstream error: WriteError");
        return;
    }
    let _ = upstream.flush();

    let mut resp_buf = Vec::with_capacity(4096);
    let mut limited = upstream.take((MAX_BODY_BYTES + 16_384) as u64);
    if limited.read_to_end(&mut resp_buf).is_err() || resp_buf.is_empty() {
        let _ = write_text_error(&mut writer, 502, "Bad Gateway", "upstream error: ReadError");
        return;
    }
    let _ = writer.write_all(&resp_buf);
}

fn default_allowlist_path() -> PathBuf {
    if let Ok(exe) = env::current_exe() {
        if let Some(dir) = exe.parent() {
            let sibling = dir.join("proxy-allowlist.txt");
            if sibling.is_file() {
                return sibling;
            }
        }
    }
    PathBuf::from("features/sandbox/proxy-allowlist.txt")
}

fn main() {
    let args: Vec<String> = env::args().collect();
    let mut host = String::from("0.0.0.0");
    let mut port: u16 = 8888;
    let mut allowlist_path = default_allowlist_path();
    let mut check_target: Option<String> = None;

    let mut i = 1;
    while i < args.len() {
        match args[i].as_str() {
            "--host" if i + 1 < args.len() => {
                host = args[i + 1].clone();
                i += 2;
            }
            "--port" if i + 1 < args.len() => {
                port = args[i + 1].parse().unwrap_or(8888);
                i += 2;
            }
            "--allowlist" if i + 1 < args.len() => {
                allowlist_path = PathBuf::from(&args[i + 1]);
                i += 2;
            }
            "--check" if i + 1 < args.len() => {
                check_target = Some(args[i + 1].clone());
                i += 2;
            }
            _ => i += 1,
        }
    }

    let allowlist = load_allowlist(&allowlist_path);
    if let Some(h) = check_target {
        let (allowed, rule) = check_host(&h, &allowlist);
        println!("{{\"allowed\": {allowed}, \"rule\": \"{rule}\"}}");
        return;
    }

    let bind_addr = format!("{host}:{port}");
    let listener = TcpListener::bind(&bind_addr).expect("bind failed");
    println!(
        "sandbox egress proxy on {} ({} allowlisted hosts)",
        bind_addr,
        allowlist.len()
    );
    let _ = io::stdout().flush();

    let allowlist = std::sync::Arc::new(allowlist);
    for conn in listener.incoming() {
        let Ok(stream) = conn else { continue };
        let al = allowlist.clone();
        thread::spawn(move || handle_client(stream, &al));
    }
}
