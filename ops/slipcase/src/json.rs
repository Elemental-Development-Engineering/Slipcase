//! JSON used at the Compose/admin boundary. Keep number lexemes exact, including large IDs.
use std::{collections::BTreeMap, fmt};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum JsonValue {
    Null,
    Bool(bool),
    Number(String),
    String(String),
    Array(Vec<Self>),
    Object(BTreeMap<String, Self>),
}
impl JsonValue {
    pub fn get(&self, key: &str) -> Option<&Self> {
        match self {
            Self::Object(obj) => obj.get(key),
            _ => None,
        }
    }
    pub fn as_str(&self) -> Option<&str> {
        match self {
            Self::String(s) => Some(s),
            _ => None,
        }
    }
}

fn quoted(s: &str, f: &mut fmt::Formatter<'_>) -> fmt::Result {
    f.write_str("\"")?;
    for c in s.chars() {
        match c {
            '"' => f.write_str("\\\"")?,
            '\\' => f.write_str("\\\\")?,
            '\n' => f.write_str("\\n")?,
            '\t' => f.write_str("\\t")?,
            '\r' => f.write_str("\\r")?,
            '\0'..='\x1f' => write!(f, "\\u{:04x}", c as u32)?,
            _ => write!(f, "{c}")?,
        }
    }
    f.write_str("\"")
}
impl fmt::Display for JsonValue {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Null => f.write_str("null"),
            Self::Bool(b) => b.fmt(f),
            Self::Number(n) => f.write_str(n),
            Self::String(s) => quoted(s, f),
            Self::Array(a) => {
                f.write_str("[")?;
                for (i, v) in a.iter().enumerate() {
                    if i > 0 {
                        f.write_str(",")?;
                    }
                    v.fmt(f)?;
                }
                f.write_str("]")
            }
            Self::Object(o) => {
                f.write_str("{")?;
                for (i, (k, v)) in o.iter().enumerate() {
                    if i > 0 {
                        f.write_str(",")?;
                    }
                    quoted(k, f)?;
                    f.write_str(":")?;
                    v.fmt(f)?;
                }
                f.write_str("}")
            }
        }
    }
}

struct Parser<'a>(&'a str);
type Parse<T> = Result<T, &'static str>;
impl<'a> Parser<'a> {
    fn ws(&mut self) {
        self.0 = self.0.trim_start_matches([' ', '\t', '\r', '\n']);
    }
    fn take(&mut self, prefix: &str) -> bool {
        if let Some(rest) = self.0.strip_prefix(prefix) {
            self.0 = rest;
            true
        } else {
            false
        }
    }
    fn hex4(&mut self) -> Parse<u32> {
        let digits = self
            .0
            .get(..4)
            .filter(|s| s.bytes().all(|b| b.is_ascii_hexdigit()))
            .ok_or("invalid Unicode escape")?;
        self.0 = &self.0[4..];
        u32::from_str_radix(digits, 16).map_err(|_| "invalid Unicode escape")
    }
    fn unicode(&mut self) -> Parse<char> {
        let mut cp = self.hex4()?;
        if (0xd800..=0xdbff).contains(&cp) {
            if !self.take("\\u") {
                return Err("missing low surrogate");
            }
            let low = self.hex4()?;
            if !(0xdc00..=0xdfff).contains(&low) {
                return Err("invalid low surrogate");
            }
            cp = 0x10000 + ((cp - 0xd800) << 10) + (low - 0xdc00);
        }
        char::from_u32(cp).ok_or("invalid Unicode scalar")
    }
    fn ch(&mut self) -> Parse<char> {
        let c = self
            .0
            .chars()
            .next()
            .ok_or("unexpected end of JSON string")?;
        self.0 = &self.0[c.len_utf8()..];
        Ok(c)
    }
    fn string(&mut self) -> Parse<String> {
        if !self.take("\"") {
            return Err("expected string");
        }
        let mut out = String::new();
        loop {
            let c = match self.ch()? {
                '"' => return Ok(out),
                '\0'..='\x1f' => return Err("unescaped control character"),
                '\\' => match self.ch()? {
                    'u' => self.unicode()?,
                    'b' => '\x08',
                    'f' => '\x0c',
                    'n' => '\n',
                    'r' => '\r',
                    't' => '\t',
                    c @ ('"' | '\\' | '/') => c,
                    _ => return Err("invalid JSON escape"),
                },
                c => c,
            };
            out.push(c);
        }
    }
    fn digits(&mut self) -> Parse<()> {
        let rest = self.0.trim_start_matches(|c: char| c.is_ascii_digit());
        if rest.len() == self.0.len() {
            return Err("expected digit");
        }
        self.0 = rest;
        Ok(())
    }
    fn number(&mut self) -> Parse<JsonValue> {
        let start = self.0;
        self.take("-");
        if !self.take("0") {
            self.digits()?;
        }
        if self.take(".") {
            self.digits()?;
        }
        if self.take("e") || self.take("E") {
            if !self.take("+") {
                self.take("-");
            }
            self.digits()?;
        }
        Ok(JsonValue::Number(
            start[..start.len() - self.0.len()].into(),
        ))
    }
    fn value(&mut self, depth: usize) -> Parse<JsonValue> {
        self.ws();
        if self.0.starts_with(['[', '{']) && depth >= 64 {
            return Err("JSON nesting limit exceeded");
        }
        if self.take("[") {
            let mut values = Vec::new();
            self.ws();
            if !self.take("]") {
                loop {
                    values.push(self.value(depth + 1)?);
                    self.ws();
                    if self.take("]") {
                        break;
                    }
                    if !self.take(",") {
                        return Err("expected comma in array");
                    }
                }
            }
            Ok(JsonValue::Array(values))
        } else if self.take("{") {
            let mut fields = BTreeMap::new();
            self.ws();
            if !self.take("}") {
                loop {
                    self.ws();
                    let key = self.string()?;
                    self.ws();
                    if !self.take(":") {
                        return Err("expected colon");
                    }
                    if fields.insert(key, self.value(depth + 1)?).is_some() {
                        return Err("duplicate object key");
                    }
                    self.ws();
                    if self.take("}") {
                        break;
                    }
                    if !self.take(",") {
                        return Err("expected comma in object");
                    }
                }
            }
            Ok(JsonValue::Object(fields))
        } else if self.take("true") {
            Ok(JsonValue::Bool(true))
        } else if self.take("false") {
            Ok(JsonValue::Bool(false))
        } else if self.take("null") {
            Ok(JsonValue::Null)
        } else if self.0.starts_with('"') {
            self.string().map(JsonValue::String)
        } else {
            self.number()
        }
    }
}
pub fn parse(input: &str) -> Parse<JsonValue> {
    let mut p = Parser(input);
    let v = p.value(0)?;
    p.ws();
    if !p.0.is_empty() {
        return Err("trailing JSON input");
    }
    Ok(v)
}

/// Compose versions emit either a JSON array or a stream of one object per line.
pub fn compose_rows(input: &str) -> Parse<Vec<JsonValue>> {
    let rows = if input.trim_start().starts_with('[') {
        let JsonValue::Array(rows) = parse(input)? else {
            unreachable!()
        };
        rows
    } else {
        input
            .lines()
            .filter(|l| !l.trim().is_empty())
            .map(parse)
            .collect::<Result<_, _>>()?
    };
    if rows.iter().any(|r| !matches!(r, JsonValue::Object(_))) {
        return Err("expected Compose ps object");
    }
    Ok(rows)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn strings_and_surrogates() {
        let s = parse(r#""\"\\\/\b\f\n\r\t\u00e9\uD83D\uDCDA""#).unwrap();
        assert_eq!(s.as_str(), Some("\"\\/\x08\x0c\n\r\té📚"));
        assert_eq!(parse(&s.to_string()), Ok(s));
    }
    #[test]
    fn escaped_key_like_text_stays_inside_its_string() {
        let value = parse(r##"{"name":"real.zip","reason":"hostile\n  \"name\": \"evil.zip\"","nested":{"name":"nested.zip"}}"##).unwrap();
        assert_eq!(
            value.get("name").and_then(JsonValue::as_str),
            Some("real.zip")
        );
        assert_eq!(
            value.get("reason").and_then(JsonValue::as_str),
            Some("hostile\n  \"name\": \"evil.zip\"")
        );
        assert_eq!(
            value
                .get("nested")
                .and_then(|v| v.get("name"))
                .and_then(JsonValue::as_str),
            Some("nested.zip")
        );
        assert_eq!(parse(&value.to_string()), Ok(value));
    }

    #[test]
    fn structure_and_numbers() {
        let s = r#" {"a":[null,true,false,{},[],-0,1.23e-999,18446744073709551617]} "#;
        let v = parse(s).unwrap();
        assert_eq!(parse(&v.to_string()), Ok(v));
    }
    #[test]
    fn invalid() {
        for s in [
            "",
            " ",
            "01",
            "-",
            "1.",
            "1e+",
            "NaN",
            "+1",
            "[1,]",
            "[1 2]",
            "{\"x\":1,}",
            "{\"a\":0,\"a\":1}",
            "null x",
            "\"\x01\"",
            r#""\x20""#,
            r#""\uD800""#,
            r#""\uDC00""#,
            r#""\uD800\u0020""#,
            r#""\u0+12""#,
        ] {
            assert!(parse(s).is_err(), "{s}");
        }
    }
    #[test]
    fn depth() {
        for (depth, ok) in [(64, true), (65, false), (10000, false)] {
            assert_eq!(
                parse(&format!("{}0{}", "[".repeat(depth), "]".repeat(depth))).is_ok(),
                ok
            );
        }
    }
    #[test]
    fn ndjson() {
        let rows = compose_rows("{\"State\":\"running\"}\n{\"State\":\"exited\"}\n").unwrap();
        assert_eq!(rows.len(), 2);
        assert_eq!(
            compose_rows(&JsonValue::Array(rows.clone()).to_string()),
            Ok(rows)
        );
        assert!(compose_rows("null\n{}").is_err());
        assert!(compose_rows("[true]").is_err());
        assert!(compose_rows("").unwrap().is_empty());
    }
}
