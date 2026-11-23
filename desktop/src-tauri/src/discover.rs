//! Finding the workspace with nothing typed: on this computer first (the server's own
//! computer), then on the local network, on the ports it is usually served on. A server
//! counts only when it answers `/api/app/hello` as one of these. Only outgoing
//! connections: nothing listens, so no firewall question is asked.

use std::net::{IpAddr, Ipv4Addr, SocketAddr, TcpStream};
use std::sync::mpsc;
use std::thread;
use std::time::Duration;

use serde::{Deserialize, Serialize};

/// The web app's dev port, then the API's own (where it serves the built web app).
pub const PORTS: [u16; 2] = [5173, 8000];
const CONNECT: Duration = Duration::from_millis(350);
const WORKERS: usize = 64;

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct Found {
    pub origin: String,
    pub name: String,
}

#[derive(Deserialize)]
struct Hello {
    app: String,
    #[serde(default)]
    name: String,
}

fn agent(timeout: Duration) -> ureq::Agent {
    ureq::AgentBuilder::new()
        .timeout_connect(timeout)
        .timeout(timeout * 2)
        .redirects(0)
        .user_agent(concat!("second-self-app/", env!("CARGO_PKG_VERSION")))
        .build()
}

/// The server's own word that this origin is one of these: its name, or None.
pub fn hello(origin: &str, timeout: Duration) -> Option<String> {
    let r = agent(timeout).get(&format!("{origin}/api/app/hello")).call().ok()?;
    let h: Hello = r.into_json().ok()?;
    (h.app == "second-self").then_some(h.name)
}

/// Whether the origin answers at all (any HTTP answer counts: a 502 is the API
/// restarting behind a web server that is there).
pub fn answers(origin: &str, timeout: Duration) -> bool {
    match agent(timeout).get(&format!("{origin}/api/health")).call() {
        Ok(_) | Err(ureq::Error::Status(..)) => true,
        Err(ureq::Error::Transport(_)) => false,
    }
}

/// On this computer: the server's own computer opens its own workspace.
pub fn on_this_computer() -> Option<Found> {
    PORTS.iter().find_map(|port| {
        let origin = format!("http://localhost:{port}");
        hello(&origin, Duration::from_millis(1200)).map(|name| Found { origin, name })
    })
}

/// The addresses to try: every host of this computer's private IPv4 networks (a /24
/// around each address; at most two networks), on `PORTS`.
pub fn candidates(own: &[Ipv4Addr]) -> Vec<SocketAddr> {
    let mut out = Vec::new();
    let mut nets: Vec<[u8; 3]> = Vec::new();
    for ip in own {
        if !ip.is_private() || ip.is_loopback() {
            continue;
        }
        let o = ip.octets();
        let net = [o[0], o[1], o[2]];
        if nets.contains(&net) || nets.len() >= 2 {
            continue;
        }
        nets.push(net);
        for host in 1..=254u8 {
            for port in PORTS {
                out.push(SocketAddr::new(IpAddr::V4(Ipv4Addr::new(net[0], net[1], net[2], host)), port));
            }
        }
    }
    out
}

fn own_addresses() -> Vec<Ipv4Addr> {
    if_addrs::get_if_addrs()
        .unwrap_or_default()
        .into_iter()
        .filter(|i| !i.is_loopback())
        .filter_map(|i| match i.ip() {
            IpAddr::V4(v4) => Some(v4),
            IpAddr::V6(_) => None,
        })
        .collect()
}

/// On the local network: every server that answers as one of these.
pub fn on_network() -> Vec<Found> {
    let all = candidates(&own_addresses());
    let (tx, rx) = mpsc::channel();
    let chunks: Vec<Vec<SocketAddr>> = all.chunks(all.len().div_ceil(WORKERS).max(1)).map(|c| c.to_vec()).collect();
    for chunk in chunks {
        let tx = tx.clone();
        thread::spawn(move || {
            for addr in chunk {
                if TcpStream::connect_timeout(&addr, CONNECT).is_ok() {
                    let _ = tx.send(addr);
                }
            }
        });
    }
    drop(tx);
    let open: Vec<SocketAddr> = rx.iter().collect();
    let mut found: Vec<Found> = open
        .into_iter()
        .filter_map(|addr| {
            let origin = format!("http://{}:{}", addr.ip(), addr.port());
            hello(&origin, Duration::from_millis(1500)).map(|name| Found { origin, name })
        })
        .collect();
    found.sort_by(|a, b| a.origin.cmp(&b.origin));
    // one server on both ports (the web app and the API that serves it): keep the web app's
    let mut seen_hosts: Vec<String> = Vec::new();
    found.retain(|f| {
        let host = crate::origin::host_of(&f.origin).rsplit_once(':').map(|(h, _)| h.to_string()).unwrap_or_default();
        if seen_hosts.contains(&host) {
            return false;
        }
        seen_hosts.push(host);
        true
    });
    found
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_private_networks_are_looked_at_and_at_most_two() {
        let c = candidates(&[Ipv4Addr::new(192, 168, 1, 40)]);
        assert_eq!(c.len(), 254 * PORTS.len());
        assert!(c.contains(&"192.168.1.20:5173".parse().unwrap()));
        assert!(!c.iter().any(|a| a.to_string().starts_with("192.168.1.0:") || a.to_string().starts_with("192.168.1.255:")));
        assert!(candidates(&[Ipv4Addr::new(203, 0, 113, 9), Ipv4Addr::new(127, 0, 0, 1), Ipv4Addr::new(100, 64, 0, 1)]).is_empty());
        let three = [Ipv4Addr::new(10, 0, 0, 2), Ipv4Addr::new(10, 0, 0, 3), Ipv4Addr::new(172, 16, 5, 5), Ipv4Addr::new(192, 168, 9, 9)];
        assert_eq!(candidates(&three).len(), 2 * 254 * PORTS.len());
    }
}
