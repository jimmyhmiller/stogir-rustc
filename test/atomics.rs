//! Every update of memory that others see, in each width and order: what each gives and
//! leaves, and that none is lost among several threads.
#![cfg_attr(target_has_atomic = "128", feature(integer_atomics))]
use std::hint::black_box as bb;
use std::sync::atomic::Ordering::{self, *};
use std::sync::atomic::*;

const ORDERS: [Ordering; 5] = [Relaxed, Acquire, Release, AcqRel, SeqCst];
fn mixed(sum: &mut u64, x: u128) {
    *sum = (*sum ^ x as u64 ^ (x >> 64) as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15).rotate_left(23);
}

macro_rules! widths {
    ($($name:ident $atomic:ident $t:ident)*) => { $(
        fn $name() {
            let mut sum = 0;
            let a = $atomic::new(0);
            let values = [0, 1, 2, 100, $t::MAX, $t::MIN, $t::MAX / 3, ($t::MAX / 5).wrapping_mul(2), $t::MAX - 1, 0x5A];
            for x in values { for y in values {
                let (x, y) = (bb(x), bb(y));
                let mut each = |f: &dyn Fn() -> $t| {
                    a.store(x, Relaxed);
                    let was = f();
                    mixed(&mut sum, was as u128);
                    mixed(&mut sum, a.load(SeqCst) as u128);
                };
                // An order known only as it runs, and each said where it is.
                for order in ORDERS {
                    each(&|| a.swap(y, order)); each(&|| a.fetch_add(y, order)); each(&|| a.fetch_sub(y, order));
                    each(&|| a.fetch_and(y, order)); each(&|| a.fetch_nand(y, order)); each(&|| a.fetch_or(y, order));
                    each(&|| a.fetch_xor(y, order)); each(&|| a.fetch_max(y, order)); each(&|| a.fetch_min(y, order));
                }
                each(&|| a.swap(y, AcqRel)); each(&|| a.fetch_add(7, Relaxed)); each(&|| a.fetch_sub(1, Release)); each(&|| a.fetch_and(!1, Acquire));
                each(&|| { a.fetch_or(y, SeqCst); 0 });
                each(&|| a.compare_exchange(x, y, SeqCst, Relaxed).unwrap());
                each(&|| a.compare_exchange(x.wrapping_add(1), y, AcqRel, Acquire).unwrap_err());
                each(&|| loop { if let Ok(was) = a.compare_exchange_weak(x, y, Release, Relaxed) { break was } });
                each(&|| a.fetch_update(Relaxed, Relaxed, |z| (z != y).then(|| z.wrapping_mul(3))).unwrap_or_else(|z| z ^ 1));
                for (store, load) in [(Relaxed, Relaxed), (Release, Acquire), (SeqCst, SeqCst)] {
                    a.store(y, store);
                    mixed(&mut sum, a.load(load) as u128);
                }
            } }
            // What is beside it stays as it was.
            let near: [$atomic; 3] = [const { $atomic::new(0x55) }; 3];
            const ROUNDS: usize = 4000;
            let (high, met) = (&$atomic::new(0), &$atomic::new(0));
            std::thread::scope(|s| for k in 0..4 {
                let near = &near;
                s.spawn(move || for i in 0..ROUNDS {
                    near[1].fetch_add(1, Relaxed);
                    high.fetch_max((k * ROUNDS + i) as $t, AcqRel);
                    if i % 2 == 0 { met.fetch_xor(1 << k, SeqCst); } else { while { let z = met.load(Relaxed); met.compare_exchange_weak(z, z.wrapping_add(16), AcqRel, Relaxed).is_err() } {} }
                });
            });
            let most = (0..4 * ROUNDS).map(|x| x as $t).max().unwrap();
            println!("{} {sum:x} {near:?} {} {met:?}", stringify!($t), high.load(SeqCst) == most);
        }
    )* };
}
widths! {
    of_u8 AtomicU8 u8  of_i8 AtomicI8 i8  of_u16 AtomicU16 u16  of_i16 AtomicI16 i16
    of_u32 AtomicU32 u32  of_i32 AtomicI32 i32  of_u64 AtomicU64 u64  of_i64 AtomicI64 i64
    of_usize AtomicUsize usize  of_isize AtomicIsize isize
}
#[cfg(target_has_atomic = "128")]
widths! { of_u128 AtomicU128 u128  of_i128 AtomicI128 i128 }

fn pointers() {
    let mut all = [1u32, 2, 3, 4];
    let (first, a) = (all.as_mut_ptr(), AtomicPtr::new(all.as_mut_ptr()));
    let at = |p: *mut u32| unsafe { p.offset_from(first) };
    println!("{} {}", at(a.fetch_ptr_add(bb(2), SeqCst)), at(a.load(Acquire)));
    println!("{} {}", at(a.swap(first.wrapping_add(3), AcqRel)), at(a.load(Relaxed)));
    println!("{:?}", a.compare_exchange(first, first, SeqCst, SeqCst).map_err(at).map(at));
    let b = AtomicBool::new(true);
    println!("{} {} {} {} {b:?}", b.fetch_and(bb(false), SeqCst), b.fetch_nand(bb(true), AcqRel), b.fetch_xor(true, Relaxed), b.fetch_not(SeqCst));
}
// One thread's two writes as another sees them.
fn in_order() {
    let (data, ready) = (&AtomicU64::new(0), &AtomicU32::new(0));
    for round in 1..500 {
        std::thread::scope(|s| {
            s.spawn(move || { data.store(round, Relaxed); if round % 2 == 0 { fence(Release); ready.store(round as u32, Relaxed) } else { ready.store(round as u32, Release) } });
            s.spawn(move || {
                while ready.load(Relaxed) != round as u32 { std::hint::spin_loop() }
                fence(Acquire);
                compiler_fence(SeqCst);
                assert_eq!(data.load(Relaxed), round);
            });
        });
    }
    println!("in order");
}
fn main() {
    of_u8(); of_i8(); of_u16(); of_i16(); of_u32(); of_i32(); of_u64(); of_i64(); of_usize(); of_isize();
    #[cfg(target_has_atomic = "128")]
    { of_u128(); of_i128(); }
    pointers();
    in_order();
}
