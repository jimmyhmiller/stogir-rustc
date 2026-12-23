//! What a debugger shows of these variables, optimized, is compared with what it
//! shows where nothing is (variables.py): so each has values of its own, and none is
//! ever 0, which is what a debugger may show of what is nowhere (debug.py asks for that).
use std::hint::black_box as opaque;

#[derive(Clone, Copy, Debug, PartialEq)]
struct Point {
    x: i64,
    y: i64,
    tag: u16,
}

#[derive(Clone, Debug)]
enum Shape {
    Dot(i64),
    Line { from: i64, to: i64 },
    Many(Vec<i64>),
}

fn mix(seed: u64, step: u64) -> u64 {
    let spread = seed ^ (seed >> 29);
    let scaled = spread.wrapping_mul(0xBF58_476D_1CE4_E5B9);
    let turned = scaled.rotate_left(17) ^ step;
    turned.wrapping_add(0x9E37_79B9_7F4A_7C15)
}

#[inline(never)]
fn totals(values: &[i64], bias: i64) -> (i64, i64, f64) {
    let mut sum = bias * 1001;
    let mut largest = i64::MIN + 77;
    let mut mean = 0.25f64;
    for (index, value) in (3i64..).zip(values) {
        let weighted = value * index;
        sum += weighted;
        if weighted > largest {
            largest = weighted;
        }
        let share = weighted as f64 / 1000.0;
        mean = mean * 0.5 + share;
    }
    let spread = largest - sum;
    (sum, spread, mean)
}

#[inline(never)]
fn walk(start: Point, steps: u32) -> Point {
    let mut at = start;
    let mut heading = 7_000_001i64;
    // Not a copy of `steps`, which rustc itself would make one variable with it.
    let mut count = steps * 2 + 900;
    while count != 900 {
        let turn = at.x.wrapping_mul(31) ^ heading;
        heading = turn % 100_003;
        at.x += heading;
        at.y -= turn >> 5;
        at.tag = at.tag.wrapping_add(turn as u16);
        count -= 2;
    }
    let end = Point { tag: at.tag | 0x4000, ..at };
    end
}

#[inline(never)]
fn size(shape: &Shape, scale: i64) -> i64 {
    match shape {
        Shape::Dot(only) => {
            let twice = only * 2 + 600_011;
            twice * scale
        }
        Shape::Line { from, to } => {
            let length = to - from;
            let grown = length * scale + 500_009;
            grown
        }
        Shape::Many(all) => {
            let mut kept = 400_009i64;
            for one in all {
                let part = one * scale;
                kept ^= part;
            }
            kept
        }
    }
}

#[inline(never)]
fn spill(a: u64, b: u64, c: u64, d: u64) -> u64 {
    let p = mix(a, 1);
    let q = mix(b, 2);
    let r = mix(c, 3);
    let s = mix(d, 4);
    let t = mix(p ^ q, 5);
    let u = mix(q ^ r, 6);
    let v = mix(r ^ s, 7);
    let w = mix(s ^ p, 8);
    let one = opaque(p.wrapping_add(t));
    let two = opaque(q.wrapping_add(u));
    let three = opaque(r.wrapping_add(v));
    let four = opaque(s.wrapping_add(w));
    let wide = (one as u128) * (two as u128);
    let folded = (wide >> 64) as u64 ^ wide as u64;
    folded ^ three ^ four ^ p ^ q ^ r ^ s ^ t ^ u ^ v ^ w
}

#[inline(never)]
fn real(x: f64, y: f32) -> f64 {
    let scaled = x * 3.125 + 0.0625;
    let single = y * 1.5 - 8.75;
    let joined = scaled + f64::from(single);
    let root = joined.abs().sqrt();
    root + opaque(scaled) + f64::from(opaque(single))
}

#[inline(never)]
fn captured(limit: i64) -> i64 {
    let base = limit * 13 + 900_007;
    let mut calls = 800_003i64;
    let mut add = |by: i64| {
        let stepped = by * base;
        calls += stepped & 0xFFFF;
        calls
    };
    let first = add(limit);
    let second = add(first);
    first ^ second ^ calls
}

#[inline(never)]
fn table(rows: usize) -> i64 {
    let mut cells = [[90_009i64; 4]; 4];
    let mut filled = 80_021i64;
    for row in 1..=rows {
        for column in 1..=4 {
            let cell = (row * 4 + column) as i64 * 1009 + 70_001;
            cells[row - 1][column - 1] = cell;
            filled += cell;
        }
    }
    let corner = cells[rows - 1][3];
    let edge: i64 = cells.iter().map(|line| line[0]).sum();
    corner * 3 + edge + filled
}

#[inline(never)]
fn depth(left: u32, carried: u64) -> u64 {
    let next = carried.wrapping_mul(6_364_136_223).wrapping_add(u64::from(left));
    if left == 1 {
        return next;
    }
    let below = depth(left - 1, next);
    below ^ next
}

fn main() {
    let values: Vec<i64> = (1..9).map(|k| opaque(k) * k * 37 - 11).collect();
    let (sum, spread, mean) = totals(&values, opaque(5));
    let end = walk(Point { x: 12_345, y: -6_789, tag: 3 }, opaque(6));
    let shapes = [Shape::Dot(opaque(19)), Shape::Line { from: 23, to: opaque(2_929) }, Shape::Many(values.clone())];
    let sizes: Vec<i64> = shapes.iter().map(|shape| size(shape, opaque(43))).collect();
    let spilled = spill(opaque(101), opaque(202), opaque(303), opaque(404));
    let floats = real(opaque(2.75), opaque(6.5));
    println!("{sum} {spread} {mean} {end:?} {sizes:?} {spilled} {floats}");
    println!("{} {} {}", captured(opaque(17)), table(opaque(4)), depth(opaque(6), 99));
}
