use crate::*;
use axum::{Extension, http::StatusCode as Code};
use sqlx::Row;

type Reply = Result<Json<Value>, Code>;
fn db(e: sqlx::Error) -> Code {
    eprintln!("workspace: {e}");
    Code::INTERNAL_SERVER_ERROR
}
fn valid(v: &str) -> bool {
    !v.trim().is_empty() && v.len() <= 256
}
#[derive(Deserialize)]
pub struct Lookup {
    app: String,
    hours: Option<i64>,
    version: Option<String>,
    asset: Option<String>,
    fingerprint: Option<String>,
}
#[derive(Deserialize)]
pub struct Definition {
    app: String,
    name: String,
    owner: String,
    fields: Value,
}
pub async fn define(State(pool): State<SqlitePool>, Json(d): Json<Definition>) -> Reply {
    let app = d.app.trim();
    let name = d.name.trim();
    let owner = d.owner.trim();
    let fields = d.fields.as_object().ok_or(Code::BAD_REQUEST)?;
    if !valid(app)
        || !valid(name)
        || owner.len() > 100
        || fields.len() > 64
        || fields.iter().any(|(key, t)| {
            !valid(key)
                || !matches!(
                    t.as_str(),
                    Some("string" | "number" | "boolean" | "array" | "object")
                )
        })
    {
        return Err(Code::BAD_REQUEST);
    }
    sqlx::query("INSERT INTO definitions VALUES(?,?,?,?) ON CONFLICT(app,name) DO UPDATE SET owner=excluded.owner,fields=excluded.fields")
        .bind(app).bind(name).bind(owner).bind(d.fields.to_string()).execute(&pool).await.map_err(db)?;
    Ok(Json(json!({"ok":true})))
}
pub async fn validate(
    tx: &mut sqlx::Transaction<'_, sqlx::Sqlite>,
    app: &str,
    name: &str,
    e: &Value,
    id: i64,
) -> Result<(), sqlx::Error> {
    let rules: Option<String> =
        sqlx::query_scalar("SELECT fields FROM definitions WHERE app=? AND name=?")
            .bind(app)
            .bind(name)
            .fetch_optional(&mut **tx)
            .await?;
    let mut errors = Vec::new();
    if let Some(rules) = rules {
        let fields: serde_json::Map<String, Value> =
            serde_json::from_str(&rules).map_err(|e| sqlx::Error::Decode(Box::new(e)))?;
        for (key, expected) in fields {
            let v = e
                .get("properties")
                .and_then(|p| p.get(&key))
                .or_else(|| e.get(&key));
            let observed = match v {
                Some(Value::Bool(_)) => "boolean",
                Some(Value::Number(_)) => "number",
                Some(Value::String(_)) => "string",
                Some(Value::Array(_)) => "array",
                Some(Value::Object(_)) => "object",
                _ => "missing",
            };
            if expected.as_str() != Some(observed) {
                errors.push(format!(
                    "{key} 期望 {}，实际 {observed}",
                    expected.as_str().unwrap_or("?")
                ))
            }
        }
    } else {
        errors.push("未登记".into())
    }
    if !errors.is_empty() {
        sqlx::query("INSERT INTO violations VALUES(?,?)")
            .bind(id)
            .bind(errors.join(" / "))
            .execute(&mut **tx)
            .await?;
    }
    Ok(())
}
pub async fn catalog(State(pool): State<SqlitePool>, Query(p): Query<Lookup>) -> Reply {
    let now = millis();
    let rows=sqlx::query("WITH recent AS (SELECT name,count(*) n,count(v.event_id) bad,max(reason) example,max(received) last
 FROM events e LEFT JOIN violations v ON e.id=v.event_id WHERE app=?1 AND kind='custom' AND received BETWEEN ?2 AND ?3 GROUP BY name),
 names AS (SELECT name FROM definitions WHERE app=?1 UNION SELECT name FROM recent)
 SELECT names.name,owner,fields,n,bad,example,last FROM names LEFT JOIN recent USING(name) LEFT JOIN definitions ON definitions.app=?1 AND definitions.name=names.name ORDER BY coalesce(bad,0) DESC,names.name")
 .bind(p.app).bind(now-p.hours.unwrap_or(24).clamp(1,720)*3600000).bind(now).fetch_all(&pool).await.map_err(db)?;
    Ok(Json(Value::Array(rows.iter().map(|r|json!({"name":r.get::<String,_>(0),"owner":r.get::<Option<String>,_>(1),"fields":r.get::<Option<String>,_>(2),"count":r.get::<Option<i64>,_>(3).unwrap_or(0),"bad":r.get::<Option<i64>,_>(4).unwrap_or(0),"example":r.get::<Option<String>,_>(5),"last":r.get::<Option<i64>,_>(6)})).collect())))
}

#[derive(Deserialize, serde::Serialize)]
pub struct Panel {
    app: String,
    title: String,
    #[serde(default)]
    version: String,
    #[serde(default)]
    platform: String,
    #[serde(default)]
    page: String,
    #[serde(default)]
    kind: String,
    #[serde(default)]
    name: String,
    #[serde(default)]
    remove: bool,
}
pub async fn save_panel(State(pool): State<SqlitePool>, Json(p): Json<Panel>) -> Reply {
    if !valid(&p.app) || !valid(&p.title) || json!(p).to_string().len() > 4096 {
        return Err(Code::BAD_REQUEST);
    }
    if p.remove {
        sqlx::query("DELETE FROM panels WHERE app=? AND title=?")
            .bind(&p.app)
            .bind(&p.title)
            .execute(&pool)
            .await
            .map_err(db)?;
    } else {
        sqlx::query("INSERT INTO panels VALUES(?,?,?) ON CONFLICT(app,title) DO UPDATE SET config=excluded.config").bind(&p.app).bind(&p.title).bind(json!(p).to_string()).execute(&pool).await.map_err(db)?;
    }
    Ok(Json(json!({"ok":true})))
}
pub async fn panels(State(pool): State<SqlitePool>, Query(p): Query<Lookup>) -> Reply {
    let now = millis();
    let mut out = vec![];
    for config in
        sqlx::query_scalar::<_, String>("SELECT config FROM panels WHERE app=? ORDER BY title")
            .bind(&p.app)
            .fetch_all(&pool)
            .await
            .map_err(db)?
    {
        let c: Panel = serde_json::from_str(&config).map_err(|_| Code::INTERNAL_SERVER_ERROR)?;
        let (events,users,sessions,errors):(i64,i64,i64,i64)=sqlx::query_as("SELECT count(*),count(DISTINCT visitor),count(DISTINCT session),count(*) FILTER(WHERE kind='error') FROM events WHERE app=?1 AND occurred BETWEEN ?2 AND ?3 AND (?4='' OR version=?4) AND (?5='' OR platform=?5) AND (?6='' OR page=?6) AND (?7='' OR kind=?7) AND (?8='' OR name=?8)")
 .bind(&p.app).bind(now-p.hours.unwrap_or(24).clamp(1,720)*3600000).bind(now).bind(&c.version).bind(&c.platform).bind(&c.page).bind(&c.kind).bind(&c.name).fetch_one(&pool).await.map_err(db)?;
        out.push(
            json!({"filter":c,"events":events,"users":users,"sessions":sessions,"errors":errors}),
        )
    }
    Ok(Json(Value::Array(out)))
}

#[derive(Deserialize)]
pub struct Deployment {
    app: String,
    version: String,
    revision: String,
    asset: Option<String>,
    map: Option<Value>,
}
pub async fn deploy(State(pool): State<SqlitePool>, Json(p): Json<Deployment>) -> Reply {
    if !valid(&p.app)
        || !valid(&p.version)
        || !valid(&p.revision)
        || p.asset.is_some() != p.map.is_some()
    {
        return Err(Code::BAD_REQUEST);
    }
    let mut tx = pool.begin_with("BEGIN IMMEDIATE").await.map_err(db)?;
    if let (Some(map), Some(asset)) = (p.map, p.asset) {
        if !valid(&asset)
            || asset.contains('/')
            || map["version"] != 3
            || !map["mappings"].is_string()
            || !map["sources"].is_array()
        {
            return Err(Code::BAD_REQUEST);
        }
        sqlx::query("INSERT INTO maps VALUES(?,?,?,?) ON CONFLICT(app,version,asset) DO UPDATE SET data=excluded.data").bind(&p.app).bind(&p.version).bind(asset).bind(map.to_string()).execute(&mut *tx).await.map_err(db)?;
    }
    sqlx::query("INSERT INTO deployments VALUES(?,?,?,?) ON CONFLICT(app,version) DO UPDATE SET revision=excluded.revision,published=excluded.published")
 .bind(p.app).bind(p.version).bind(p.revision).bind(millis()).execute(&mut *tx).await.map_err(db)?;
    tx.commit().await.map_err(db)?;
    Ok(Json(json!({"ok":true})))
}
pub async fn builds(State(pool): State<SqlitePool>, Query(p): Query<Lookup>) -> Reply {
    if let (Some(v), Some(a)) = (p.version, p.asset) {
        let raw: String =
            sqlx::query_scalar("SELECT data FROM maps WHERE app=? AND version=? AND asset=?")
                .bind(p.app)
                .bind(v)
                .bind(a)
                .fetch_optional(&pool)
                .await
                .map_err(db)?
                .ok_or(Code::NOT_FOUND)?;
        return Ok(Json(
            serde_json::from_str(&raw).map_err(|_| Code::INTERNAL_SERVER_ERROR)?,
        ));
    }
    let rows=sqlx::query_as::<_,(String,String,i64,i64)>("SELECT version,revision,published,count(asset) FROM deployments LEFT JOIN maps USING(app,version) WHERE app=? GROUP BY version ORDER BY published DESC LIMIT 100").bind(p.app).fetch_all(&pool).await.map_err(db)?;
    Ok(Json(json!(rows)))
}
#[derive(Deserialize)]
pub struct Note {
    app: String,
    fingerprint: String,
    body: String,
}
pub async fn note(
    State(pool): State<SqlitePool>,
    Extension(member): Extension<access::Member>,
    Json(n): Json<Note>,
) -> Reply {
    if n.body.trim().is_empty() || n.body.len() > 4000 {
        return Err(Code::BAD_REQUEST);
    }
    let r=sqlx::query("INSERT INTO notes(app,fingerprint,author,body,created) SELECT app,fingerprint,?,?,? FROM events WHERE app=? AND fingerprint=? AND kind='error' LIMIT 1").bind(member.name).bind(n.body).bind(millis()).bind(n.app).bind(n.fingerprint).execute(&pool).await.map_err(db)?;
    if r.rows_affected() == 0 {
        return Err(Code::NOT_FOUND);
    }
    Ok(Json(json!({"ok":true})))
}
pub async fn notes(State(pool): State<SqlitePool>, Query(p): Query<Lookup>) -> Reply {
    let rows=sqlx::query_as::<_,(String,String,i64)>("SELECT author,body,created FROM notes WHERE app=? AND fingerprint=? ORDER BY id DESC LIMIT 100").bind(p.app).bind(p.fingerprint).fetch_all(&pool).await.map_err(db)?;
    Ok(Json(json!(rows)))
}
