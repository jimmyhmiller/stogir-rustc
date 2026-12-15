// Exercise the floating point formatting paths in serde_json's dependencies.
use std::io::Write;

fn main() {
    let mut output = Vec::new();
    let mut bits = 0xb693_7c9b_4301_04fd_u64;
    for _ in 0..50_000 {
        bits ^= bits << 13;
        bits ^= bits >> 7;
        bits ^= bits << 17;
        let wide = f64::from_bits(bits);
        let narrow = f32::from_bits(bits as u32);
        serde_json::to_writer(&mut output, &(wide, narrow)).unwrap();
        output.push(b'\n');
    }
    for f in [
        0.0,
        -0.0,
        f64::MAX,
        f64::MIN_POSITIVE,
        f64::from_bits(1),
        f64::NAN,
    ] {
        serde_json::to_writer(&mut output, &f).unwrap();
        output.push(b'\n');
    }
    std::io::stdout().write_all(&output).unwrap();
}
