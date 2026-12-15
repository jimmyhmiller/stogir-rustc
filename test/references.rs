//! What a reference promises, and where the promise ends: every place a value
//! read through one may be kept, and those where it must be read again.
use std::cell::Cell;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicPtr, AtomicU64, Ordering};

struct Pair { a: u64, b: u64, c: Cell<u64>, list: [u64; 4] }

static KEPT: AtomicPtr<u64> = AtomicPtr::new(std::ptr::null_mut());
static SEEN: AtomicU64 = AtomicU64::new(0);

#[inline(never)] fn set(to: &mut u64, v: u64) { *to = v }
#[inline(never)] fn set_second(_: &mut u64, to: &mut u64, v: u64) { *to = v }
#[inline(never)] fn set_or_throw(to: &mut u64, v: u64) { *to = v; if v % 3 == 0 { panic!("after the write") } }
#[inline(never)] fn note(v: &u64) { SEEN.fetch_add(*v, Ordering::Relaxed); }
#[inline(never)] fn keep(p: *mut u64) { KEPT.store(p, Ordering::Relaxed) }
#[inline(never)] fn bump_kept() { unsafe { *KEPT.load(Ordering::Relaxed) += 1 } }
#[inline(never)] fn part(p: &mut Pair, second: bool) -> &mut u64 { if second { &mut p.b } else { &mut p.a } }
#[inline(never)] fn through(slot: &mut &mut u64, v: u64) { **slot = v }

// Calls that are given another object, and calls given this one.
#[inline(never)] fn others(p: &mut Pair, q: &mut u64) -> u64 {
    let a = p.a;
    set(q, a + 1);
    let b = p.a;
    set(&mut p.a, b + 5);
    set_second(&mut p.b, q, 9);
    note(&p.b);
    a ^ b.rotate_left(7) ^ p.a.rotate_left(13) ^ p.b.rotate_left(21) ^ *q
}

// What a callee wrote before it threw is seen where that is caught.
#[inline(never)] fn caught(v: u64) -> u64 {
    let mut x = 1;
    let thrown = catch_unwind(AssertUnwindSafe(|| set_or_throw(&mut x, v))).is_err();
    x * 2 + thrown as u64
}

struct Last<'a>(&'a mut u64, &'a Cell<u64>);
impl Drop for Last<'_> { fn drop(&mut self) { self.1.set(self.1.get() * 31 + *self.0) } }
#[inline(never)] fn cleaned(v: u64, out: &Cell<u64>) {
    let mut x = 4;
    let last = Last(&mut x, out);
    set_or_throw(&mut *last.0, v);
    note(last.0);
}

// The address was kept, through a pointer that may be written through.
#[inline(never)] fn escaped(p: &mut Pair) -> u64 {
    let raw = &raw mut p.a;
    keep(raw);
    let before = unsafe { *raw };
    bump_kept();
    let after = unsafe { *raw };
    before * 1000 + after
}

// What is written through a reference made from this one.
#[inline(never)] fn reborrowed(p: &mut Pair, second: bool) -> u64 {
    let (a, b) = (p.a, p.b);
    let r = part(p, second);
    *r += 100;
    let mut s = &mut *r;
    let more = *s + 1;
    through(&mut s, more);
    (a ^ p.a.rotate_left(9)) + (b ^ p.b.rotate_left(17))
}

// A shared reference to what can change all the same.
#[inline(never)] fn interior(p: &Pair, q: &Pair) -> u64 {
    let x = p.c.get();
    let a = p.a;
    q.c.set(x + 3);
    note(&q.a);
    p.c.get() * 100 + x + (a ^ p.a)
}

// Each time round is a call with references of its own.
#[inline(never)] fn rounds<'a>(p: &'a mut [u64; 2], q: &'a mut [u64; 2], n: u64, sum: u64) -> u64 {
    if n == 0 { return sum }
    let before = p[0];
    q[0] += n;
    q[1] ^= before;
    rounds(q, p, n - 1, sum.wrapping_mul(7) + before + p_sum(n))
}
#[inline(always)] fn p_sum(n: u64) -> u64 { n * n }

#[inline(never)] fn indexed(p: &mut Pair, i: usize, other: &[u64]) -> u64 {
    let mut t = p.b;
    for k in 0..other.len() {
        p.list[(i + k) & 3] = other[k] + p.b;
        t = t.wrapping_mul(3) + p.list[k & 3] + p.a + other[0];
    }
    t
}

#[inline(never)] fn copied(p: &mut Pair, q: &Pair, n: usize) -> u64 {
    let (a, b) = (q.a, p.a);
    p.list[..n].copy_from_slice(&q.list[..n]);
    p.list[n % 4] += q.list[0];
    a + b + q.a + p.a + p.list.iter().sum::<u64>() + q.list[n % 4]
}

// A small loop with a known number of rounds, left early or not.
#[inline(never)] fn probes(next: &[u16; 8], from: u16, most: u16, want: u16) -> (u16, u32) {
    let (mut at, mut n) = (from, 0);
    loop {
        for _ in 0..3 {
            let to = next[(at & 7) as usize];
            if to == 0 || from.wrapping_sub(to) > most || want > 600 { return (at, n) }
            at = to;
            n += 1;
            if to & 15 == want { return (to, n + 100) }
        }
        n += 1000;
        if n > 9000 { return (at, n) }
    }
}

fn pair(k: u64) -> Pair { Pair { a: k, b: k * 3 + 1, c: Cell::new(k + 7), list: [k, k + 1, k * 5, 11] } }

fn main() {
    std::panic::set_hook(Box::new(|_| {}));
    for k in 0..9u64 {
        let (mut p, q, mut x) = (pair(k), pair(k + 20), k);
        println!("others {}", others(&mut p, &mut x));
        println!("caught {}", caught(k));
        let out = Cell::new(1);
        let _ = catch_unwind(AssertUnwindSafe(|| cleaned(k, &out)));
        println!("cleaned {}", out.get());
        println!("escaped {}", escaped(&mut p));
        println!("reborrowed {}", reborrowed(&mut p, k & 1 == 0));
        println!("interior {} {}", interior(&p, &p), interior(&p, &q));
        println!("rounds {}", rounds(&mut [k, 2], &mut [3, k], k * 5, 0));
        println!("indexed {}", indexed(&mut p, k as usize, &[k, 2, 3, k * k, 5]));
        println!("copied {}", copied(&mut p, &q, (k % 5) as usize));
        let next = [3, 9, 17, 4, 33, 0, 21, 40u16];
        println!("probes {:?} {:?}", probes(&next, k as u16 + 50, 60, k as u16), probes(&next, k as u16 + 50, 30 + k as u16, 601 - (k as u16 & 1) * 600));
    }
    println!("seen {}", SEEN.load(Ordering::Relaxed));
}
