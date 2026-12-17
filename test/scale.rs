//! Operations used by the Tokio and Turbopack graphs, with no external dependencies.
#![feature(used_with_arg)]
#[cfg_attr(target_arch = "aarch64", path = "arm64.rs")]
#[cfg_attr(target_arch = "x86_64", path = "x64.rs")]
mod machine;
use std::cell::Cell;
use std::hint::black_box;
use std::sync::atomic::{
    AtomicI16, AtomicPtr, AtomicU16, AtomicU32, AtomicU64, AtomicU8,
    Ordering::{AcqRel, Acquire, Relaxed, SeqCst},
};
use std::sync::Barrier;
use std::thread;

static DROPS: AtomicU32 = AtomicU32::new(0);
struct Local(Cell<u64>);
impl Drop for Local {
    fn drop(&mut self) {
        assert_ne!(self.0.get(), 0);
        DROPS.fetch_add(1, SeqCst);
    }
}
thread_local! {
    static VALUE: Cell<u64> = const { Cell::new(0x123456789abcdef0) };
    static ZERO: Cell<u32> = const { Cell::new(0) };
    static GUARD: Local = const { Local(Cell::new(0)) };
}

#[used(linker)]
#[cfg_attr(target_os = "macos", link_section = "__DATA,reg_items,regular,no_dead_strip")]
#[cfg_attr(target_os = "linux", link_section = "reg_items")]
static ITEM_A: u64 = 29;
#[used(linker)]
#[cfg_attr(target_os = "macos", link_section = "__DATA,reg_items,regular,no_dead_strip")]
#[cfg_attr(target_os = "linux", link_section = "reg_items")]
static ITEM_B: u64 = 97;
extern "C" {
    #[cfg_attr(target_os = "macos", link_name = "\x01section$start$__DATA$reg_items")]
    #[cfg_attr(target_os = "linux", link_name = "__start_reg_items")]
    static FIRST: u64;
    #[cfg_attr(target_os = "macos", link_name = "\x01section$end$__DATA$reg_items")]
    #[cfg_attr(target_os = "linux", link_name = "__stop_reg_items")]
    static END: u64;
}

fn concurrency() {
    let bytes = AtomicU8::new(0xf8);
    assert_eq!(bytes.fetch_add(9, AcqRel), 0xf8);
    assert_eq!(bytes.fetch_sub(2, Relaxed), 1);
    assert_eq!(bytes.fetch_and(0xa5, Acquire), 0xff);
    assert_eq!(bytes.fetch_or(0x06, SeqCst), 0xa5);
    assert_eq!(bytes.fetch_xor(0x04, AcqRel), 0xa7);
    assert_eq!(bytes.compare_exchange(3, 72, SeqCst, Acquire), Err(0xa3));
    assert_eq!(bytes.compare_exchange(0xa3, 72, SeqCst, Acquire), Ok(0xa3));
    assert_eq!(bytes.swap(11, AcqRel), 72);
    let signed = AtomicI16::new(-12);
    assert_eq!(signed.fetch_max(-7, AcqRel), -12);
    assert_eq!(signed.fetch_min(-100, AcqRel), -7);
    assert_eq!(signed.load(Acquire), -100);
    let unsigned = AtomicU16::new(0x8001);
    assert_eq!(unsigned.fetch_min(0x7fff, SeqCst), 0x8001);
    assert_eq!(unsigned.fetch_max(0x8123, SeqCst), 0x7fff);
    assert_eq!(unsigned.load(Relaxed), 0x8123);
    let (mut a, mut b) = (3u64, 4u64);
    let p = &raw mut a;
    let q = &raw mut b;
    let ptr = AtomicPtr::new(p);
    assert_eq!(ptr.swap(q, AcqRel), p);
    assert_eq!(ptr.compare_exchange(q, p, AcqRel, Acquire), Ok(q));

    let count = AtomicU64::new(0);
    let barrier = Barrier::new(6);
    thread::scope(|s| {
        let mut workers = Vec::new();
        for id in 1..=6u64 {
            let (count, barrier) = (&count, &barrier);
            workers.push(s.spawn(move || {
                assert_eq!(VALUE.replace(id), 0x123456789abcdef0);
                assert_eq!(ZERO.replace(id as u32), 0);
                GUARD.with(|g| g.0.set(id));
                barrier.wait();
                for _ in 0..5000 {
                    // It only grows, so this is not what it is: always tried again, as coverage is compared.
                    let mut n = count.load(Acquire).wrapping_sub(1);
                    while let Err(actual) = count.compare_exchange_weak(n, n.wrapping_add(1), AcqRel, Acquire) {
                        std::hint::spin_loop();
                        n = actual;
                    }
                }
                assert_eq!(VALUE.get(), id);
                assert_eq!(ZERO.get(), id as u32);
            }));
        }
        for worker in workers {
            worker.join().unwrap();
        }
    });
    assert_eq!(count.load(Acquire), 30000);
    assert_eq!(DROPS.load(SeqCst), 6);
    assert_eq!(ZERO.get(), 0);
    assert_eq!(VALUE.get(), 0x123456789abcdef0);
}

#[inline(never)]
fn switch(x: u128) -> u64 {
    let y = match x {
        0 => 7,
        1 => 31,
        0x1_0000_0000_0000_0000 => 19,
        0x1_0000_0000_0000_0001 => 23,
        0x8000_0000_0000_0000_0000_0000_0000_0001 => 27,
        u128::MAX => 37,
        _ => 0,
    };
    black_box(y + 3)
}

fn main() {
    machine::check();
    unsafe {
        let ptr = &raw const FIRST;
        assert_eq!((&raw const END).addr() - ptr.addr(), 16);
        assert_eq!(ptr.read() + ptr.wrapping_add(1).read(), 126);
    }
    concurrency();
    let mut digest = 19u128;
    let mut add = |x: u128| digest = digest.rotate_left(13) ^ x;
    let mut ints = vec![0u128, 1, 2, 3, u128::MAX, i128::MAX as u128, 1 << 127];
    for bit in [23u32, 24, 52, 53, 54, 63, 64, 65, 87, 99, 123, 126] {
        for d in 0..=3 {
            ints.push((1u128 << bit) + d);
            ints.push((1u128 << bit) - d);
        }
    }
    for &x in &ints {
        let x = black_box(x);
        add(switch(x) as u128);
        add(x.swap_bytes());
        add(x.reverse_bits());
        add((x.count_ones() + x.leading_zeros() + x.trailing_zeros()) as u128);
        add((x as f32).to_bits() as u128);
        add((x as f64).to_bits() as u128);
        add(((x as i128) as f32).to_bits() as u128);
        add(((x as i128) as f64).to_bits() as u128);
        for &y in &ints {
            let y = black_box(y);
            let (a, b) = (x as i128, y as i128);
            for (v, over) in [
                a.overflowing_add(b),
                a.overflowing_sub(b),
                a.overflowing_mul(b),
            ] {
                add(v as u128);
                add(over as u128);
            }
            for (v, over) in [
                x.overflowing_add(y),
                x.overflowing_sub(y),
                x.overflowing_mul(y),
            ] {
                add(v);
                add(over as u128);
            }
            add(a.saturating_sub(b) as u128);
            add(a.saturating_add(b) as u128);
            add(x.saturating_add(y));
            add(x.saturating_sub(y));
        }
    }
    for x in [
        f64::NAN,
        f64::INFINITY,
        f64::NEG_INFINITY,
        0.0,
        -0.0,
        1.5,
        -2.5,
        127.9,
        -128.1,
        65537.0,
        3.5e26,
        -3.5e26,
        2f64.powi(127),
        -2f64.powi(127),
        f64::from_bits(2f64.powi(127).to_bits() - 1),
        2f64.powi(128),
        1e200,
    ] {
        let x = black_box(x);
        add(x as i8 as u128);
        add(x as u16 as u128);
        add(x as u32 as u128);
        add(x as u64 as u128);
        add(x as u128);
        add(x as i128 as u128);
        add(x as f32 as u128);
        add(x as f32 as i128 as u128);
        for v in [
            x.min(3.0),
            x.max(-1.0),
            x.round(),
            x.floor(),
            x.ceil(),
            x.trunc(),
            x.round_ties_even(),
            x.copysign(-1.0),
        ] {
            add(if v.is_nan() { 0 } else { v.to_bits() as u128 });
        }
    }
    let x = black_box(3.25f64);
    add((x % 2.75).to_bits() as u128);
    add(x.powi(black_box(-3)).to_bits() as u128);
    add(x.powf(black_box(1.5)).to_bits() as u128);
    add(x.log2().to_bits() as u128);
    println!("{digest}");
    machine::transfer();
}
