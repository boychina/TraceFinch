use crate::*;
use std::collections::HashSet;
use tokio::process::Command;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Tenant {
    id: String,
    port: u16,
    write_key: String,
    members: Vec<access::Member>,
    webhook: Option<String>,
    clickhouse: Option<String>,
}
pub async fn run(file: &str) -> Result<(), Box<dyn std::error::Error>> {
    let tenants: Vec<Tenant> = serde_json::from_slice(&std::fs::read(file)?)?;
    let root = std::path::PathBuf::from(env::var("FINCH_DATA_DIR").unwrap_or("teams".into()));
    let mut ids = HashSet::new();
    let mut ports = HashSet::new();
    let mut keys = HashSet::new();
    if tenants.is_empty() {
        return Err("No teams configured".into());
    }
    for t in &tenants {
        let mut names = HashSet::new();
        if t.id.is_empty()
            || !t
                .id
                .bytes()
                .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'-')
            || !ids.insert(&t.id)
            || t.port == 0
            || !ports.insert(t.port)
            || t.write_key.len() < 20
            || !t
                .write_key
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || c == b'-' || c == b'_')
            || !keys.insert(&t.write_key)
            || !t.members.iter().any(|m| m.role == "admin")
        {
            return Err("Invalid team id, port, write key or missing admin".into());
        }
        for m in &t.members {
            if m.name.trim().is_empty()
                || !names.insert(&m.name)
                || m.token.len() < 20
                || !m.token.bytes().all(|c| c.is_ascii_graphic())
                || !keys.insert(&m.token)
                || !matches!(m.role.as_str(), "viewer" | "editor" | "admin")
            {
                return Err("Invalid member or duplicate token".into());
            }
        }
    }
    std::fs::create_dir_all(&root)?;
    let mut workers = tokio::task::JoinSet::new();
    for t in &tenants {
        let mut cmd = Command::new(env::current_exe()?);
        cmd.kill_on_drop(true)
            .env_remove("FINCH_TEAMS")
            .env_remove("FINCH_VIEWER_TOKEN")
            .env_remove("FINCH_WEBHOOK")
            .env_remove("FINCH_CH_URL")
            .env("FINCH_DB", root.join(format!("{}.db", t.id)))
            .env("FINCH_PORT", t.port.to_string())
            .env("FINCH_TEAM", &t.id)
            .env("FINCH_MEMBERS", serde_json::to_string(&t.members)?)
            .env(
                "FINCH_ADMIN_TOKEN",
                &t.members.iter().find(|m| m.role == "admin").unwrap().token,
            )
            .env("FINCH_WRITE_KEY", &t.write_key)
            .env("FINCH_STRICT", "1");
        if let Some(url) = &t.webhook {
            cmd.env("FINCH_WEBHOOK", url);
        }
        if let Some(url) = &t.clickhouse {
            cmd.env("FINCH_CH_URL", url);
        }
        if env::var("FINCH_CONTAINER").as_deref() == Ok("1") {
            let replay = t.port.checked_add(1).ok_or("Invalid port")?;
            if ports.contains(&replay) {
                return Err("Reserve port+1 for replay".into());
            }
            cmd.env("FINCH_REPLAY_PORT", replay.to_string());
        } else {
            cmd.env("FINCH_REPLAY_PORT", "0");
        }
        let mut child = cmd.spawn()?;
        workers.spawn(async move { child.wait().await });
    }
    tokio::select! {
        _ = shutdown_signal() => Ok(()),
        _ = workers.join_next() => Err("Team process exited; stopping supervisor".into())
    }
}

async fn shutdown_signal() {
    #[cfg(unix)]
    {
        let mut terminate =
            match tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()) {
                Ok(signal) => signal,
                Err(_) => {
                    let _ = tokio::signal::ctrl_c().await;
                    return;
                }
            };
        tokio::select! {
            _ = tokio::signal::ctrl_c() => {}
            _ = terminate.recv() => {}
        }
    }
    #[cfg(not(unix))]
    {
        let _ = tokio::signal::ctrl_c().await;
    }
}
