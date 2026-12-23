//! What programs do with the most used crates and with the generic parts of the
//! standard library, over text and records made here, the same in every run.
#![feature(test)]
extern crate test;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BinaryHeap, HashMap};
use std::fmt::Write;
use std::io::{Read, Write as _};
use std::sync::LazyLock;
use test::{black_box, Bencher};

struct Random(u64);
impl Random {
    fn next(&mut self) -> u64 { self.0 ^= self.0 << 13; self.0 ^= self.0 >> 7; self.0 ^= self.0 << 17; self.0 }
    fn below(&mut self, n: u64) -> u64 { self.next() % n }
}
const WORDS: [&str; 24] = ["the", "of", "and", "Sherlock", "a", "Holmes", "in", "that", "was", "Watson", "street", "1887", "0x3fa9", "letter", "upon",
    "said", "john.smith@example.com", "2024-11-05", "window", "192.168.0.14", "morning", "I", "Baker", "Irene Adler"];
static TEXT: LazyLock<String> = LazyLock::new(|| {
    let (mut r, mut s) = (Random(0x9e3779b97f4a7c15), String::new());
    while s.len() < 200_000 { s.push_str(WORDS[(r.below(24) * r.below(24) / 24) as usize]); s.push(if r.below(12) == 0 { '\n' } else { ' ' }) }
    s
});
#[derive(Serialize, Deserialize, Clone, PartialEq)]
struct Person { id: u64, name: String, email: Option<String>, score: f64, tags: Vec<String>, place: Place, active: bool }
#[derive(Serialize, Deserialize, Clone, PartialEq)]
struct Place { lat: f64, lon: f64, city: String }
static PEOPLE: LazyLock<Vec<Person>> = LazyLock::new(|| {
    let mut r = Random(77);
    (0..1000).map(|id| Person {
        id: r.next() >> r.below(60), name: format!("{} \"{}\"", WORDS[r.below(24) as usize], id), email: (r.below(3) > 0).then(|| format!("p{id}@example.com")),
        score: r.below(1_000_000) as f64 / 997.0, tags: (0..r.below(5)).map(|_| WORDS[r.below(24) as usize].to_string()).collect(),
        place: Place { lat: r.below(180_000) as f64 / 1000.0 - 90.0, lon: r.below(360_000) as f64 / 1000.0 - 180.0, city: "Zürich\n".into() }, active: r.below(2) == 0,
    }).collect()
});
static JSON: LazyLock<String> = LazyLock::new(|| serde_json::to_string(&*PEOPLE).unwrap());
static NUMBERS: LazyLock<Vec<u64>> = LazyLock::new(|| { let mut r = Random(5); (0..20_000).map(|_| r.next()).collect() });

macro_rules! patterns { ($($name:ident $re:literal;)*) => { $(#[bench] fn $name(b: &mut Bencher) {
    let re = regex::Regex::new($re).unwrap();
    b.bytes = TEXT.len() as u64;
    b.iter(|| re.find_iter(black_box(&TEXT)).map(|m| m.len()).sum::<usize>());
})* } }
patterns! {
    regex_literal "Sherlock Holmes";
    regex_alternation "Sherlock|Watson|Irene Adler|Baker";
    regex_email r"[a-z.]+@[a-z]+\.com";
    regex_date r"\b\d{4}-\d{2}-\d{2}\b";
    regex_address r"(?:\d{1,3}\.){3}\d{1,3}";
    regex_lines r"(?m)^.*Watson.*$";
    regex_nocase r"(?i)holmes\s+\w+";
}
#[bench] fn regex_captures(b: &mut Bencher) {
    let re = regex::Regex::new(r"(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})").unwrap();
    b.iter(|| re.captures_iter(black_box(&TEXT)).map(|c| c["y"].parse::<u32>().unwrap() + c["d"].parse::<u32>().unwrap()).sum::<u32>());
}
#[bench] fn regex_replace(b: &mut Bencher) { let re = regex::Regex::new(r"(\w+)@(\w+)").unwrap(); b.iter(|| re.replace_all(black_box(&TEXT), "$2 at $1").len()); }
#[bench] fn regex_compile(b: &mut Bencher) { b.iter(|| regex::Regex::new(black_box(r"(?i)(\w+)\s+(?:[a-f0-9]{8}-){2}|\p{Greek}+x?")).unwrap()); }

#[bench] fn json_parse_typed(b: &mut Bencher) { b.bytes = JSON.len() as u64; b.iter(|| serde_json::from_str::<Vec<Person>>(black_box(&JSON)).unwrap()); }
#[bench] fn json_parse_value(b: &mut Bencher) { b.bytes = JSON.len() as u64; b.iter(|| serde_json::from_str::<serde_json::Value>(black_box(&JSON)).unwrap()); }
#[bench] fn json_write_typed(b: &mut Bencher) { b.bytes = JSON.len() as u64; b.iter(|| serde_json::to_string(black_box(&*PEOPLE)).unwrap()); }
#[bench] fn json_write_value(b: &mut Bencher) { let v: serde_json::Value = serde_json::from_str(&JSON).unwrap(); b.iter(|| serde_json::to_string_pretty(black_box(&v)).unwrap()); }

fn brotlied() -> Vec<u8> { let mut out = vec![]; brotli::CompressorWriter::new(&mut out, 4096, 5, 20).write_all(TEXT.as_bytes()).unwrap(); out }
#[bench] fn brotli_compress(b: &mut Bencher) { b.bytes = TEXT.len() as u64; b.iter(brotlied); }
#[bench] fn brotli_decompress(b: &mut Bencher) {
    let z = brotlied(); b.bytes = TEXT.len() as u64;
    b.iter(|| { let mut out = vec![]; brotli::Decompressor::new(black_box(&z[..]), 4096).read_to_end(&mut out).unwrap(); out });
}
#[bench] fn deflate_compress(b: &mut Bencher) { b.bytes = TEXT.len() as u64; b.iter(|| miniz_oxide::deflate::compress_to_vec(black_box(TEXT.as_bytes()), 6)); }
#[bench] fn deflate_decompress(b: &mut Bencher) { let z = miniz_oxide::deflate::compress_to_vec(TEXT.as_bytes(), 6); b.bytes = TEXT.len() as u64; b.iter(|| miniz_oxide::inflate::decompress_to_vec(black_box(&z)).unwrap()); }

#[bench] fn std_sort(b: &mut Bencher) { b.iter(|| { let mut v = NUMBERS.clone(); v.sort(); v }); }
#[bench] fn std_sort_unstable(b: &mut Bencher) { b.iter(|| { let mut v = NUMBERS.clone(); v.sort_unstable(); v }); }
#[bench] fn std_sort_strings(b: &mut Bencher) { let w: Vec<&str> = TEXT.split_whitespace().collect(); b.iter(|| { let mut v = w.clone(); v.sort(); v }); }
#[bench] fn std_hashmap_count(b: &mut Bencher) { b.iter(|| { let mut m = HashMap::new(); for w in TEXT.split_whitespace() { *m.entry(w).or_insert(0u32) += 1; } m }); }
#[bench] fn std_btreemap(b: &mut Bencher) { b.iter(|| { let mut m = BTreeMap::new(); for (i, n) in NUMBERS.iter().enumerate() { m.insert(*n, i); } m.range(1u64 << 62..).map(|(_, i)| *i).sum::<usize>() }); }
#[bench] fn std_heap(b: &mut Bencher) { b.iter(|| { let mut h: BinaryHeap<_> = NUMBERS.iter().copied().collect(); let mut s = 0u64; while let Some(x) = h.pop() { s = s.rotate_left(1) ^ x } s }); }
#[bench] fn std_format(b: &mut Bencher) { b.iter(|| { let mut s = String::new(); for p in &*PEOPLE { write!(s, "{:>8} {:<20} {:.3} {:?}\n", p.id, p.name, p.score, p.email).unwrap(); } s }); }
#[bench] fn std_chars(b: &mut Bencher) { b.bytes = TEXT.len() as u64; b.iter(|| black_box(&TEXT).chars().filter(|c| c.is_alphanumeric()).map(|c| c.to_ascii_uppercase() as u64).sum::<u64>()); }
#[bench] fn std_parse(b: &mut Bencher) { let w: Vec<String> = NUMBERS.iter().map(|n| n.to_string()).collect(); b.iter(|| w.iter().map(|w| w.parse::<u64>().unwrap()).fold(0, u64::wrapping_add)); }
#[bench] fn std_float_sum(b: &mut Bencher) { let v: Vec<f64> = NUMBERS.iter().map(|&n| n as f64 / 3.0).collect(); b.iter(|| black_box(&v).iter().zip(&v[1..]).map(|(a, b)| (a - b) * (a - b)).fold(0.0, |s, x| s + x)); }
#[bench] fn matrix_product(b: &mut Bencher) {
    const N: usize = 96; let a: Vec<f64> = NUMBERS[..N * N].iter().map(|&n| n as f64).collect();
    b.iter(|| { let a = black_box(&a); let mut c = vec![0.0; N * N]; for i in 0..N { for k in 0..N { let x = a[i * N + k]; for j in 0..N { c[i * N + j] += x * a[k * N + j]; } } } c });
}
