//! Comparisons, choices, constants and products in the shapes that have
//! instructions of their own, and loops that say which case comes next: what
//! each gives for values at and beside every edge.
use std::cmp::Ordering;
use std::hint::black_box;
use std::panic::{catch_unwind, AssertUnwindSafe};

const EDGES: [u64; 26] = [
    0, 1, 2, 3, 7, 8, 31, 32, 63, 64, 255, 256, 4095, 4096, 4097, 65535, 65536, 0x7fff_ffff, 0x8000_0000, 0xffff_ffff,
    0x1_0000_0000, 0x7fff_ffff_ffff_ffff, 0x8000_0000_0000_0000, 0xffff_ffff_ffff_f000, 0xffff_ffff_ffff_fffe, u64::MAX,
];

fn mix(h: &mut u64, v: u64) { *h = (*h ^ v).wrapping_mul(0x9e37_79b9_7f4a_7c15).rotate_left(23) }

/// What `f` gives for every two of the edges, as one number.
fn every(name: &str, f: fn(u64, u64) -> u64) {
    let mut h = 0;
    for a in EDGES { for b in EDGES { mix(&mut h, black_box(f)(a, b)) } }
    println!("{name} {h:016x}");
}

macro_rules! shapes { ($($name:ident($a:ident, $b:ident) $body:expr;)*) => {
    $(#[inline(never)] fn $name($a: u64, $b: u64) -> u64 { $body })*
    fn shapes() { $(every(stringify!($name), $name);)* }
} }

shapes! {
    // Compared with what only an addition of the opposite takes, and with what is shifted.
    below_minus(a, b) (a as i64 > -5) as u64 + 2 * ((b as i32) < -4095) as u64 + 4 * (a == -4096i64 as u64) as u64;
    minus_wide(a, b) (a as i64 >= -0x5000) as u64 + 2 * (b as i32 == -0x7000) as u64 + 4 * (a > 0x7ff000) as u64;
    against_negated(a, b) (a == b.wrapping_neg()) as u64 + 2 * (a as u32 != (b as u32).wrapping_neg()) as u64;
    lowest(a, b) (a as i64 > i64::MIN) as u64 + 2 * ((b as i32) <= i32::MIN) as u64 + 4 * (a as i64 >= b as i64) as u64;
    shifted_up(a, b) (a < b << 3) as u64 + 2 * (a as u32 >= (b as u32) << 5) as u64 + 4 * (a << 1 == b) as u64;
    shifted_down(a, b) (a < b >> 3) as u64 + 2 * ((a as i64) < b as i64 >> 7) as u64 + 4 * (a as u32 == b as u32 >> 4) as u64;
    masked(a, b) (a & b == 0) as u64 + 2 * (a & 0xff0 != 0) as u64 + 4 * (b & 0x8000_0000 == 0) as u64 + 8 * (b as u32 & a as u32 != 0) as u64;
    // Several at once.
    all_of(a, b) (a > 7 && b < 4096 && a != b) as u64;
    any_of(a, b) (a == 7 || b > 4096 || a as i64 == -2) as u64;
    of_both(a, b) ((a > 7 && b < 64) || (a < 3 && b != 8)) as u64;
    of_both_turned(a, b) !((a > 7 || b < 64) && (a < 3 || b == 8)) as u64;
    all_of_taken(a, b) if a > 31 && b as i32 > 31 && a as u32 != b as u32 { a.wrapping_mul(b) ^ 9 } else { a / 3 };
    any_of_taken(a, b) if a as i64 <= -2 || b == 63 || a == b { a.rotate_left(9) ^ b } else { b % 7 };
    with_a_bit(a, b) if a & 4 != 0 && b > 40 { a.wrapping_add((b >> 1 >> 1) / 2) } else { b ^ 1 };
    // One of two values near each other.
    one_more(a, b) if a < b { a } else { b.wrapping_add(1) };
    one_more_if(a, b) a.wrapping_add((a & 255 == b & 255) as u64);
    one_more_narrow(a, b) (if a as u32 > b as u32 { a as u32 } else { (b as u32).wrapping_add(1) }) as u64;
    turned(a, b) if a > b { !a } else { b };
    turned_narrow(a, b) (if a as i32 > b as i32 { a as u32 } else { !(b as u32) }) as u64;
    negated(a, b) if a as i64 > b as i64 { a.wrapping_neg() } else { b };
    negated_narrow(a, b) (if a as u32 == b as u32 { 5 } else { (a as u32).wrapping_neg() }) as u64;
    size(a, b) (a as i64).wrapping_abs() as u64 ^ (b as i32).wrapping_abs() as u32 as u64;
    all_or_none(a, b) if a < b { u64::MAX } else { 0 };
    all_or_none_narrow(a, b) (if a < b { u32::MAX } else { 0 }) as u64;
    none_or_one(a, b) if a > 2 && b > 2 { 0 } else { a };
    order(a, b) a.cmp(&b) as i8 as u64 ^ ((a as i32).cmp(&(b as i32)) as i8 as u64) << 3;
    order_asked(a, b) { let c = a.cmp(&b); (c != Ordering::Less) as u64 + 2 * (c == Ordering::Less) as u64 + 4 * (c != Ordering::Greater) as u64 + 8 * (c == Ordering::Greater) as u64 + 16 * (c != Ordering::Equal) as u64 };
    beyond(a, b) a.checked_add(b).unwrap_or(77) ^ a.saturating_sub(b) ^ (a as i64).saturating_add(b as i64) as u64;
    product_beyond(a, b) a.checked_mul(b).unwrap_or(5) ^ (a as i32).checked_mul(b as i32).unwrap_or(6) as u64;
    // Constants of each kind.
    constants(a, b) match a % 17 {
        0 => 0x1234, 1 => 0xffff_ffff_ffff_0000, 2 => 0x5678_0000, 3 => 0xffff_1234, 4 => 0x0f0f_0f0f_0f0f_0f0f, 5 => 0x00ff_ff00,
        6 => 0x1234_5678_9abc_def0, 7 => 0xffff_ffff_8765_ffff, 8 => 0x8000_0000_0000_0001, 9 => 0xffff_0000_ffff_0000, 10 => 0xfffe_0000_0000,
        11 => 0xffff_fffe, 12 => 0x1_0000_0001, 13 => 0x1234_0000_5678, 14 => 0xffff_4321_ffff_ffff, 15 => 0x5555_5555, _ => b,
    };
    joined_with(a, b) (a & 0x1234_5678) ^ (b | 0xffff_0000_0000) ^ (a ^ 0x3333_3333_3333_3333).wrapping_add(b & 0xffff_fffe) ^ (a | 0x8001);
    // Products that are sums and differences.
    by_three(a, b) a.wrapping_mul(3) ^ b.wrapping_mul(9) ^ a.wrapping_mul(65) ^ b.wrapping_mul(0x1_0000_0001);
    by_seven(a, b) a.wrapping_mul(7) ^ b.wrapping_mul(31) ^ a.wrapping_mul(0xffff_ffff) ^ b.wrapping_mul(i64::MAX as u64);
    by_minus_one(a, b) a.wrapping_mul(u64::MAX) ^ (b as u32).wrapping_mul(u32::MAX) as u64 ^ (a as u16).wrapping_mul(u16::MAX) as u64;
    by_narrow(a, b) (a as u32).wrapping_mul(3) as u64 ^ (b as u32).wrapping_mul(0x7fff_ffff) as u64 ^ (a as u32).wrapping_mul(0x8000_0001) as u64;
    by_byte(a, b) (a as u8).wrapping_mul(127) as u64 ^ (b as u8).wrapping_mul(255) as u64 ^ (a as i8).wrapping_mul(17) as u64;
    less_product(a, b) a.wrapping_sub(b.wrapping_mul(a ^ 5)) ^ (b as u32).wrapping_sub((a as u32).wrapping_mul(b as u32 ^ 3)) as u64;
    rest(a, b) a % (b | 1) ^ (a as i32).wrapping_rem(b as i32 | 1) as u64;
    with_shifted(a, b) a.wrapping_add(b << 4) ^ b.wrapping_sub(a << 2) ^ (a as u32).wrapping_add((b as u32) << 9) as u64;
}

// Floats that may not be ordered.
#[inline(never)] fn floats(a: f64, b: f64, c: f32, d: f32) -> u64 {
    let one = (a < b && c >= d) as u64 + 2 * (a != b || c > d) as u64 + 4 * !(a <= b) as u64;
    let two = if a == b && !(c < d) { 8 } else { 16 };
    one + two + if a > 0.0 || d != d { 32 } else { 64 }
}

/// A loop round a switch, whose cases say which comes next: a constant, one of
/// two, or what was read.
#[inline(never)] fn steps(text: &[u8], start: u32) -> (u32, u64) {
    let (mut state, mut at, mut sum) = (start, 0, 0u64);
    loop {
        match state {
            0 => { if at == text.len() { return (state, sum) } sum = sum.rotate_left(5) ^ text[at] as u64; at += 1; state = if text[at - 1] < 90 { 1 } else { 7 } }
            1 => { sum = sum.wrapping_add(17); state = 2 }
            2 => { if sum & 1 == 0 { state = 0; continue } sum ^= 0x55; state = 9 }
            7 => { if at >= text.len() { state = 12; continue } sum = sum.wrapping_mul(3); state = text[at] as u32 & 7; at += 1 }
            9 => { sum = sum.wrapping_sub(at as u64); state = if sum & 2 == 0 { 0 } else { 70000 } }
            70000 => { sum ^= sum >> 9; state = 0 }
            12 => { sum += 1; return (state, sum) }
            s if s > 0xffff_fff0 => { sum = !sum; state = s.wrapping_add(6) }
            s => { sum = sum.wrapping_mul(s as u64); state = 0 }
        }
    }
}

/// The same, of signed states compared by order, and a flag beside them.
#[inline(never)] fn ordered(text: &[u8]) -> u64 {
    let (mut state, mut ready, mut sum) = (-1i64, false, 1u64);
    for &c in text {
        if state < 0 { sum = sum.wrapping_add(c as u64); state = 3; ready = c & 1 == 0 }
        else if state < 3 { sum = sum.wrapping_mul(5); state = -7 }
        else if ready { sum ^= (c as u64) << 8; ready = false; state = 2 }
        else if state > 3 { sum = sum.rotate_left(11); state = -1; ready = true }
        else { sum = sum.wrapping_sub(3); state = 4 }
    }
    sum ^ state as u64 ^ (ready as u64) << 40
}

/// Ways that only stop the program, among those that go on.
#[inline(never)] fn stops(list: &[u64], i: usize, by: u64) -> u64 {
    let x = list[i];
    if x == 99 { panic!("no") }
    let y = x / by;
    match y { 0 => list[i + 1], 1..=5 => list[y as usize] + 1, 6 => unreachable!(), _ => y.wrapping_sub(list.iter().rev().take(i).sum::<u64>()) }
}

fn main() {
    std::panic::set_hook(Box::new(|_| {}));
    shapes();
    let values = [0.0, -0.0, 1.5, -2.0, f64::INFINITY, f64::NAN, f64::MIN_POSITIVE];
    let mut h = 0;
    for a in values { for b in values { for c in values { for d in values { mix(&mut h, floats(a, b, c as f32, d as f32)) } } } }
    println!("floats {h:016x}");
    let text: Vec<u8> = (0..4000u32).map(|k| (k.wrapping_mul(2654435761) >> 24) as u8).collect();
    for k in 0..12 {
        let part = &text[k * 5..k * 300 + 5 * k];
        for start in [0, 1, 2, 5, 7, 9, 12, 70000, 0xffff_fffa] { println!("steps {start} {:?}", steps(part, start)) }
        println!("ordered {}", ordered(part));
    }
    let list = [7, 2, 99, 40, 0, 6, 3, 12, 1];
    for i in 0..11 { for by in 0..4 { println!("stops {:?}", catch_unwind(AssertUnwindSafe(|| stops(&list, i, by))).ok()) } }
}
