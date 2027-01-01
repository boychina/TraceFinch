use crate::*;
use axum::{
    extract::Request,
    http::{Method, StatusCode},
    middleware::Next,
    response::Response,
};
use subtle::ConstantTimeEq;

#[derive(Clone, Deserialize, serde::Serialize)]
pub struct Member {
    pub name: String,
    pub role: String,
    pub token: String,
}
#[derive(Clone)]
pub struct Access {
    members: Vec<Member>,
}
impl Access {
    pub fn from_env() -> Self {
        let token = |key| {
            env::var_os(key).map(|v| {
                let s = v.into_string().expect("Token must be ASCII");
                assert!(
                    s.len() >= 16 && s.bytes().all(|c| c.is_ascii_graphic()),
                    "Use at least 16 printable ASCII characters without spaces"
                );
                s
            })
        };
        let admin = token("FINCH_ADMIN_TOKEN");
        let viewer = token("FINCH_VIEWER_TOKEN");
        assert!(
            viewer.is_none() || (admin.is_some() && viewer != admin),
            "Viewer requires a distinct admin token"
        );
        let mut members = Vec::new();
        if let Some(token) = admin {
            members.push(Member {
                name: "admin".into(),
                role: "admin".into(),
                token,
            })
        }
        if let Some(token) = viewer {
            members.push(Member {
                name: "viewer".into(),
                role: "viewer".into(),
                token,
            })
        }
        if let Ok(raw) = env::var("FINCH_MEMBERS") {
            members = serde_json::from_str(&raw).expect("Bad member configuration");
            assert!(
                !members.is_empty(),
                "FINCH_MEMBERS requires at least one member"
            );
            let mut names = std::collections::HashSet::new();
            let mut tokens = std::collections::HashSet::new();
            for m in &members {
                assert!(
                    !m.name.trim().is_empty()
                        && matches!(m.role.as_str(), "viewer" | "editor" | "admin")
                        && names.insert(m.name.as_str())
                        && m.token.len() >= 16
                        && m.token.bytes().all(|c| c.is_ascii_graphic())
                        && tokens.insert(m.token.as_str()),
                    "Invalid FINCH_MEMBERS: unique names, roles viewer/editor/admin, distinct printable ASCII tokens of at least 16 characters"
                );
            }
        }
        Self { members }
    }
}
impl Access {
    pub fn directory(&self) -> team_admin::Directory {
        team_admin::Directory(
            self.members
                .iter()
                .map(|m| (m.name.clone(), m.role.clone()))
                .collect(),
        )
    }
}
pub async fn authorize(
    State((access, pool)): State<(Access, SqlitePool)>,
    mut req: Request,
    next: Next,
) -> Result<Response, StatusCode> {
    let supplied = req
        .headers()
        .get("authorization")
        .and_then(|h| h.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
        .unwrap_or("");
    let member = if access.members.is_empty() {
        Member {
            name: "local".into(),
            role: "admin".into(),
            token: String::new(),
        }
    } else {
        let matched = access
            .members
            .iter()
            .find(|m| bool::from(m.token.as_bytes().ct_eq(supplied.as_bytes())))
            .ok_or(StatusCode::UNAUTHORIZED)?;
        Member {
            name: matched.name.clone(),
            role: matched.role.clone(),
            token: String::new(),
        }
    };
    let admin = member.role == "admin";
    let path = req.uri().path().to_owned();
    if !admin
        && (path == "/api/team"
            || sqlx::query_scalar::<_, bool>("SELECT EXISTS(SELECT 1 FROM suspended WHERE name=?)")
                .bind(&member.name)
                .fetch_one(&pool)
                .await
                .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?)
    {
        return Err(StatusCode::FORBIDDEN);
    }
    let audit = req.method() == Method::POST && path != "/api/team";
    let actor = member.name.clone();
    let edit = member.role == "editor"
        && matches!(
            req.uri().path(),
            "/api/issues" | "/api/notes" | "/api/panels" | "/api/catalog"
        );
    if req.method() != Method::GET && !admin && !edit {
        return Err(StatusCode::FORBIDDEN);
    }
    req.extensions_mut().insert(member);
    req.extensions_mut().insert(admin);
    let mut response = next.run(req).await;
    if audit
        && let Err(err) = sqlx::query("INSERT INTO audit(at,actor,action,status) VALUES(?,?,?,?)")
            .bind(millis())
            .bind(actor)
            .bind(path)
            .bind(response.status().as_u16() as i64)
            .execute(&pool)
            .await
    {
        eprintln!("audit failed: {err}")
    }
    response
        .headers_mut()
        .insert("cache-control", "no-store".parse().unwrap());
    Ok(response)
}
#[derive(Deserialize)]
pub struct Change {
    app: String,
    enabled: Option<bool>,
}
pub async fn change(
    State(pool): State<SqlitePool>,
    Json(input): Json<Change>,
) -> Result<Json<Value>, StatusCode> {
    let app = input.app.trim();
    if app.is_empty() || app.len() > 128 {
        return Err(StatusCode::BAD_REQUEST);
    }
    let result = match input.enabled {
        None => {
            sqlx::query("INSERT INTO applications(app) VALUES(?) ON CONFLICT DO NOTHING")
                .bind(app)
                .execute(&pool)
                .await
        }
        Some(enabled) => {
            sqlx::query("UPDATE applications SET enabled=? WHERE app=?")
                .bind(enabled)
                .bind(app)
                .execute(&pool)
                .await
        }
    }
    .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
    if result.rows_affected() == 0 {
        return Err(if input.enabled.is_some() {
            StatusCode::NOT_FOUND
        } else {
            StatusCode::CONFLICT
        });
    }
    Ok(Json(json!({"app":app})))
}
