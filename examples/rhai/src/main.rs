//! A script interpreter at work: calls, loops, arrays, maps and text.
const SCRIPT: &str = r#"
fn fib(n) { if n < 2 { n } else { fib(n - 1) + fib(n - 2) } }
let found = 0;
let sieve = []; sieve.pad(20001, true);
for i in 2..20001 { if sieve[i] { found += 1; let j = i * i; while j < 20001 { sieve[j] = false; j += i; } } }
let names = #{}; let text = "";
for i in 0..3000 { let k = `k${i % 97}`; if names.contains(k) { names[k] += i; } else { names[k] = i; } if i % 10 == 0 { text += k; } }
let total = 0; for v in names.values() { total += v; }
[fib(21), found, total, text.len]
"#;

fn main() {
    let mut engine = rhai::Engine::new();
    // The default is much lower in a debug build.
    engine.set_max_call_levels(64).set_max_expr_depths(128, 64);
    let ast = engine.compile(SCRIPT).expect("the script parses");
    for _ in 0..4 {
        println!("{:?}", engine.eval_ast::<rhai::Array>(&ast).expect("the script runs"));
    }
}
