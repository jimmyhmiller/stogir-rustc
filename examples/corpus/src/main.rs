use miniz_oxide::{deflate::compress_to_vec_zlib, inflate::decompress_to_vec_zlib};
use serde_json::{json, Value};
fn main() {
    let mut rows = Vec::new();
    for i in 0..5000_u64 {
        rows.push(json!({
            "name": format!("record {i} \u{2603}"),
            "id": i,
            "tag": i%19,
            "ok": i & 7 == 0,
            "bytes": [1,2,3,i as u8],
        }));
    }
    let bytes = serde_json::to_vec(&rows).unwrap();
    let mut h = 0_u64;
    for level in [1, 6, 9] {
        let packed = compress_to_vec_zlib(&bytes, level);
        let decoded = decompress_to_vec_zlib(&packed).unwrap();
        let parsed: Vec<Value> = serde_json::from_slice(&decoded).unwrap();
        assert_eq!(bytes, decoded);
        assert_eq!(rows, parsed);
        let total: u64 = parsed
            .iter()
            .filter(|row| row["ok"] == true)
            .map(|row| row["id"].as_u64().unwrap())
            .sum();
        assert_eq!(total, 1560000);
        for &b in &packed {
            h = h.wrapping_mul(65599).wrapping_add(b as u64);
        }
        println!("{} {} {} {} {}", level, bytes.len(), packed.len(), total, h);
    }
}
