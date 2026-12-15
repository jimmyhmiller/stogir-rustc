// Parse a set of log patterns and compute prefix information that a
// search engine can use. Also check the parser's error-reporting path.
use regex_syntax::{hir::literal::Extractor, parse};

fn main() {
    let patterns = [
        r"(?<method>GET|POST|PATCH) /(?<resource>[-a-z0-9]+)$",
        r"(?i:trace|debug|info|warn|error):\s*",
        r"\b[A-Z]{2,5}-[0-9]{1,8}\b",
        r"(?m)\[(?:0[0-9]|1[0-9]|2[0-3]):[0-5][0-9]\]",
        r"\p{Greek}+(?:[-_]\p{Greek}+)*",
        r"(?-u:[a-z--[aeiou]]{2,6})",
        r"(?:ready|retry|read|red|run|restart)",
        r"(?P<key>[\w.-]+)=(?P<value>[^;\r\n]*)",
    ];
    let prefixes = Extractor::new();
    let mut fingerprint = 0u64;
    let mut count = 0;
    for shard in 0..128 {
        for pattern in patterns {
            let text = format!(r"(?m:^node-{shard} )(?s:{pattern})");
            let expression = parse(&text).unwrap();
            let props = expression.properties();
            let minimum = props.minimum_len().unwrap();
            assert!(minimum >= 7);
            let literals = prefixes.extract(&expression);
            let prefix = format!("node-{shard} ");
            let choices = literals.literals().expect("finite prefix set");
            assert!(!choices.is_empty());
            assert!(choices
                .iter()
                .all(|s| s.as_bytes().starts_with(prefix.as_bytes())));
            fingerprint = fingerprint.wrapping_mul(37).wrapping_add(minimum as u64);
            for literal in choices {
                for &b in literal.as_bytes() {
                    fingerprint = fingerprint.rotate_left(5) ^ u64::from(b);
                }
            }
            count += 1;
        }
    }
    for bad in ["[a-", r"(?P<1>abc)", "x{10,2}", r"\p{NotAClass}", "(?:abc"] {
        assert!(parse(bad).is_err());
    }
    println!("{count} regular expressions, {fingerprint:016x}");
}
