// OTLP/HTTP JSON logs. Validate the entire single-service batch before writing.
use crate::*;
use axum::{body::Bytes, http::StatusCode};
const BAD: (StatusCode, &str) = (
    StatusCode::BAD_REQUEST,
    "Expected 1..500 OTLP JSON string logs from one service.name",
);
fn attr<'a>(v: &'a Value, k: &str) -> Option<&'a str> {
    v["attributes"].as_array()?.iter().find(|a| a["key"] == k)?["value"]["stringValue"].as_str()
}
pub async fn logs(
    state: State<SqlitePool>,
    Json(v): Json<Value>,
) -> Result<Json<Value>, (StatusCode, &'static str)> {
    let mut events = vec![];
    for group in v["resourceLogs"].as_array().ok_or(BAD)? {
        let res = &group["resource"];
        let app = attr(res, "service.name").ok_or(BAD)?;
        for scope in group["scopeLogs"].as_array().ok_or(BAD)? {
            for r in scope["logRecords"].as_array().ok_or(BAD)? {
                if events.len() >= 500 {
                    return Err(BAD);
                }
                let level = match &r["severityNumber"] {
                    Value::Null => 0,
                    n => n.as_u64().filter(|n| *n <= 24).ok_or(BAD)?,
                };
                let mut e = json!({"eventType":if level>=17{"error"}else{"log"},"appCode":app,"appVersion":attr(res,"service.version"),"eventName":r["body"]["stringValue"].as_str().ok_or(BAD)?,"errStack":attr(r,"exception.stacktrace"),"sessionId":attr(r,"session.id"),"userUuid":attr(r,"user.id"),"eventUid":attr(r,"log.record.uid"),"pageUrl":attr(r,"url.path")});
                if let Some(value) = r.get("timeUnixNano") {
                    let ns = value
                        .as_u64()
                        .or_else(|| value.as_str()?.parse().ok())
                        .ok_or(BAD)?;
                    if ns > 0 {
                        e["triggerTime"] = json!(ns / 1_000_000);
                    }
                }
                events.push(e);
            }
        }
    }
    let _ = ingest::post(state, Bytes::from(json!({"eventInfo":events}).to_string())).await?;
    Ok(Json(json!({})))
}
