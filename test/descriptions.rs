// Types of every kind a debugger is told of, with what is said of few: enumerations of
// 128 bits, who may name a thing, tables of functions, tuples, unions and alignments.
#![allow(dead_code)]
use std::hint::black_box;

#[repr(u128)]
#[derive(Clone, Copy)]
enum Wide { Small = 1, Large = 1 << 100 }
#[repr(i128)]
#[derive(Clone, Copy)]
enum Below { Less = -5, Least = i128::MIN }
#[repr(i8)]
#[derive(Clone, Copy)]
enum Narrow { Under = -1, Over = 100 }
pub struct Open { pub all: u8, pub(crate) some: u16, none: [u32; 3] }
#[repr(C, align(64))]
struct Aligned { first: u8, second: Option<u128>, third: Result<(u8, i64), Box<str>> }
#[repr(C)]
union Either { whole: u64, half: [f32; 2] }
trait Speaks { fn says(&self) -> u32; }
impl Speaks for Open { fn says(&self) -> u32 { self.none[1] + self.all as u32 } }
static COUNT: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(3);
static NAMES: [&str; 2] = ["one", "two"];

#[inline(never)]
fn look<'a, const N: usize, T: Copy>(x: &'a [T; N], f: fn(u32) -> bool, g: &dyn Speaks) -> (usize, bool) {
    let count = COUNT.load(std::sync::atomic::Ordering::Relaxed) + N;
    let nothing: [u64; 0] = [];
    black_box((&x, &nothing));
    (count, f(g.says()))
}

fn main() {
    let wide = [Wide::Small, Wide::Large];
    let below = black_box([Below::Less, Below::Least]);
    let narrow = black_box((Narrow::Under, Narrow::Over));
    let open = Open { all: 2, some: 3, none: [4, 5, 6] };
    let aligned = Aligned { first: 1, second: Some(9), third: Ok((1, -1)) };
    let either = Either { whole: 1 << 62 };
    black_box((&aligned, &either, &NAMES));
    let seen = look(&wide, |x| x == 7, &open);
    println!("{seen:?} {} {} {:?}", below[1] as i128, narrow.0 as i8, unsafe { either.half });
}
