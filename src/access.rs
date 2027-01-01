use crate::*;
use axum::{
    extract::Request,
    http::{Method, StatusCode},
    middleware::Next,
    response::Response,
};
use subtle::ConstantTimeEq;

#[derive(Clone)]
pub struct Access {
    admin: Option<String>,
    viewer: Option<String>,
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
        Self { admin, viewer }
    }
}
pub async fn authorize(
    State(access): State<Access>,
    mut req: Request,
    next: Next,
) -> Result<Response, StatusCode> {
    let supplied = req
        .headers()
        .get("authorization")
        .and_then(|h| h.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
        .unwrap_or("");
    let matches = |s: &String| bool::from(s.as_bytes().ct_eq(supplied.as_bytes()));
    let admin = access.admin.as_ref().is_none_or(matches);
    if !admin && !access.viewer.as_ref().is_some_and(matches) {
        return Err(StatusCode::UNAUTHORIZED);
    }
    if req.method() != Method::GET && !admin {
        return Err(StatusCode::FORBIDDEN);
    }
    req.extensions_mut().insert(admin);
    let mut response = next.run(req).await;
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
