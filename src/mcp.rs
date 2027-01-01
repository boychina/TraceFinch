// Read-only stdio bridge to the running local server.
use crate::*;
use tokio::io::{AsyncBufReadExt, BufReader};
pub async fn serve() -> Result<(), Box<dyn std::error::Error>> {
    let port = env::var("FINCH_PORT")
        .unwrap_or("17001".into())
        .parse::<u16>()?;
    let client = reqwest::Client::builder()
        .no_proxy()
        .timeout(Duration::from_secs(15))
        .redirect(reqwest::redirect::Policy::none())
        .build()?;
    let mut lines = BufReader::new(tokio::io::stdin()).lines();
    let tools = [
        ("catalog", "埋点字典与校验结果"),
        ("daily", "日报和异常集中页面"),
        ("panels", "团队分群看板"),
        ("apps", "列出应用"),
        ("releases", "版本对比、性能分位数与新增错误"),
        ("report", "概览及数据质量"),
        ("insights", "路径、留存、问题与漏斗"),
        ("events", "近期事件，可筛选会话"),
    ];
    while let Some(line) = lines.next_line().await? {
        let Ok(msg) = serde_json::from_str::<Value>(&line) else {
            println!(
                "{}",
                json!({"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"Parse error"}})
            );
            continue;
        };
        let Some(id) = msg.get("id") else { continue };
        let mut out = json!({"jsonrpc":"2.0","id":id});
        let p = &msg["params"];
        match msg["method"].as_str().unwrap_or("") {
            "initialize" => {
                out["result"] = json!({"protocolVersion":"2025-06-18","capabilities":{"tools":{}},"serverInfo":{"name":"tracefinch","version":env!("CARGO_PKG_VERSION")}})
            }
            "ping" => out["result"] = json!({}),
            "tools/list" => {
                out["result"] = json!({"tools":tools.iter().map(|(n,d)|{
 let schema=if *n=="apps"{json!({"type":"object","properties":{}})}else{json!({"type":"object","properties":{"app":{"type":"string"},"hours":{"type":"integer"},"steps":{"type":"string"},"session":{"type":"string"},"target":{"type":"string"},"baseline":{"type":"string"},"version":{"type":"string"}},"required":["app"]})};
 json!({"name":n,"description":d,"inputSchema":schema})
 }).collect::<Vec<_>>()})
            }
            "tools/call" => {
                let name = p["name"].as_str().unwrap_or("");
                if !tools.iter().any(|t| t.0 == name) {
                    out["error"] = json!({"code":-32602,"message":"Unknown tool"})
                } else {
                    let mut req = client.get(format!("http://127.0.0.1:{port}/api/{name}"));
                    if let Ok(t) = env::var("FINCH_MCP_TOKEN") {
                        req = req.bearer_auth(t)
                    }
                    if p["arguments"].is_object() {
                        req = req.query(&p["arguments"])
                    }
                    let result = async { req.send().await?.error_for_status()?.text().await }.await;
                    out["result"] = json!({"isError":result.is_err(),"content":[{"type":"text","text":result.unwrap_or_else(|_|"Local API failed; check token, parameters and server".into())}]});
                }
            }
            _ => out["error"] = json!({"code":-32601,"message":"Unknown method"}),
        }
        println!("{out}");
    }
    Ok(())
}
