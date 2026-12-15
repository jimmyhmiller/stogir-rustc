//! Values that are live, in registers or in the frame, as a call throws:
//! what the handler reads must be what was there.
use std::hint::black_box;
use std::panic::{catch_unwind, resume_unwind, AssertUnwindSafe};

struct Log<'a>(&'a std::cell::RefCell<Vec<u64>>, u64, f64);
impl Drop for Log<'_> {
    fn drop(&mut self) {
        self.0.borrow_mut().push(self.1.wrapping_mul(31) ^ self.2.to_bits());
    }
}

#[inline(never)]
fn maybe(n: u64, at: u64) -> (u64, u64) {
    if n == at {
        resume_unwind(Box::new(n.wrapping_mul(0x9e37_79b9)));
    }
    (n.rotate_left(7) ^ at, n.wrapping_add(at))
}

#[inline(never)]
fn float(n: u64, at: u64) -> f64 {
    if n == at {
        resume_unwind(Box::new(n + 1));
    }
    n as f64 * 1.5
}

/// Small enough to be put in place of its calls, with a cleanup of its own.
fn step<'a>(log: &'a std::cell::RefCell<Vec<u64>>, n: u64, at: u64) -> u64 {
    let guard = Log(log, n, n as f64 + 0.25);
    let (a, b) = maybe(n, at);
    let f = float(n + 1000, at);
    let _ = &guard;
    a ^ b.rotate_left(3) ^ f.to_bits()
}

/// More values across the calls than there are registers for, all read after.
#[inline(never)]
fn crowded(log: &std::cell::RefCell<Vec<u64>>, seed: u64, at: u64) -> u64 {
    let mut x = [0u64; 24];
    for (i, v) in x.iter_mut().enumerate() {
        *v = black_box(seed.wrapping_mul(i as u64 + 3) ^ (i as u64) << 40);
    }
    let [a, b, c, d, e, f, g, h, i, j, k, l, m, n, o, p, q, r, s, t, u, v, w, y] = x;
    let fa = black_box(seed as f64 * 0.5);
    let fb = black_box(seed as f64 * 0.75);
    let mut sum = 0u64;
    for round in 0..4 {
        let guard = Log(log, a ^ sum, fa + fb);
        let got = catch_unwind(AssertUnwindSafe(|| step(log, round, at) ^ step(log, round + 10, at)));
        sum = sum.rotate_left(5)
            ^ match got {
                Ok(z) => z ^ b ^ c.wrapping_mul(d) ^ e ^ f ^ g ^ fa.to_bits(),
                Err(z) => *z.downcast::<u64>().unwrap() ^ h ^ i ^ j ^ k.wrapping_mul(l) ^ fb.to_bits(),
            };
        drop(guard);
        sum ^= step(log, round + 20, at);
        sum = sum.wrapping_add(m ^ n ^ o ^ p ^ q ^ r ^ s ^ t ^ u ^ v ^ w ^ y);
    }
    sum
}

/// The handler reads what the last call that returned gave.
#[inline(never)]
fn latest(log: &std::cell::RefCell<Vec<u64>>, at: u64) -> u64 {
    let mut last = Log(log, 1, 0.0);
    for i in 0..8 {
        let (a, b) = maybe(i, at);
        last.1 = a.wrapping_add(last.1.wrapping_mul(b | 1));
        last.2 += float(i + 50, at);
    }
    last.1
}

fn nested(log: &std::cell::RefCell<Vec<u64>>, depth: u64, at: u64) -> u64 {
    let _guard = Log(log, depth, 1.0);
    if depth == 0 {
        return maybe(at, at).0;
    }
    match catch_unwind(AssertUnwindSafe(|| nested(log, depth - 1, at + depth))) {
        Ok(x) => x,
        Err(e) if depth % 2 == 0 => resume_unwind(e),
        Err(e) => *e.downcast::<u64>().unwrap() ^ depth,
    }
}

fn main() {
    std::panic::set_hook(Box::new(|_| {}));
    let log = std::cell::RefCell::new(Vec::new());
    for at in 0..1100 {
        let r = catch_unwind(AssertUnwindSafe(|| crowded(&log, at * 77 + 5, at)));
        println!("crowded {at} {:?}", r.map_err(|e| *e.downcast::<u64>().unwrap()));
        let r = catch_unwind(AssertUnwindSafe(|| latest(&log, at)));
        println!("latest {at} {:?}", r.map_err(|e| *e.downcast::<u64>().unwrap()));
        let r = catch_unwind(AssertUnwindSafe(|| nested(&log, at % 9, at)));
        println!("nested {at} {:?}", r.map_err(|e| *e.downcast::<u64>().unwrap()));
        let sum = log.borrow_mut().drain(..).fold(0u64, |s, x| s.rotate_left(9) ^ x);
        println!("dropped {at} {sum:x}");
    }
}
