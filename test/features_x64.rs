//! Functions that ask for more of the machine than the program does, and what passes between
//! them and those that do not: vectors of 32 bytes by value and by reference, closures and
//! pointers, what is put in place of its call and what may not be, and what is alive in the
//! upper halves over a call. Prints what each gives, on a machine that has it all and on one
//! that has not: there only the plain way is gone.
use std::arch::x86_64::*;
use std::hint::black_box as hide;

fn words(v: __m256i) -> [u32; 8] {
    // Not its own features: the vector is only bytes here.
    unsafe { std::mem::transmute(v) }
}
#[inline(never)]
fn plain_sum(v: __m256i, w: &__m256d, k: u32) -> u64 {
    let w: [f64; 4] = unsafe { std::mem::transmute(*w) };
    words(v).iter().map(|&x| x as u64).sum::<u64>() * k as u64 + w.iter().sum::<f64>() as u64
}
#[inline(never)]
fn plain_make(k: u32) -> __m256i {
    unsafe { std::mem::transmute([k, k + 1, k + 2, k + 3, k + 4, k + 5, k + 6, k + 7]) }
}
#[inline]
fn helper(x: f32) -> f32 {
    x * 1.5 + 0.25
}

#[target_feature(enable = "avx2")]
#[inline(never)]
fn add(a: __m256i, b: __m256i, k: i32) -> __m256i {
    _mm256_add_epi32(_mm256_add_epi32(a, b), _mm256_set1_epi32(k))
}
#[target_feature(enable = "avx2")]
#[inline]
fn wide_low(a: __m256i) -> i32 {
    _mm256_extract_epi32::<0>(_mm256_mullo_epi32(a, a))
}
#[target_feature(enable = "avx2,bmi2,fma")]
#[inline(never)]
fn mixed(a: __m256d, b: __m256d, bits: u64) -> (__m256d, u64) {
    (_mm256_fmadd_pd(a, b, a), _pext_u64(bits, 0xff00ff00) ^ _pdep_u64(bits, 0x0f0f0f0f))
}
#[target_feature(enable = "avx2")]
#[inline(never)]
extern "C" fn by_c(a: __m256i, b: __m256, n: i32) -> __m256i {
    _mm256_xor_si256(_mm256_add_epi32(a, _mm256_set1_epi32(n)), _mm256_castps_si256(b))
}
// Values in whole registers over calls of functions that know of no upper halves.
#[target_feature(enable = "avx2")]
#[inline(never)]
fn over_calls(p: &[u32; 64]) -> [u32; 8] {
    let mut sum = _mm256_setzero_si256();
    let mut other = _mm256_set1_epi32(3);
    for k in 0..8 {
        let v = unsafe { _mm256_loadu_si256(p.as_ptr().add(8 * k).cast()) };
        sum = _mm256_add_epi32(sum, v);
        other = _mm256_xor_si256(other, _mm256_slli_epi32::<3>(v));
        let told = plain_sum(v, &_mm256_castsi256_pd(_mm256_setzero_si256()), hide(1));
        sum = _mm256_add_epi32(sum, _mm256_set1_epi32(told as i32));
        sum = _mm256_add_epi32(sum, plain_make(told as u32 & 7));
    }
    words(_mm256_xor_si256(sum, other))
}
// A loop that may be made of whole vectors, with a plain function put in it.
#[target_feature(enable = "avx2")]
#[inline(never)]
fn scaled(xs: &mut [f32]) {
    for x in xs {
        *x = helper(*x)
    }
}
#[inline(never)]
fn scaled_plainly(xs: &mut [f32]) {
    for x in xs {
        *x = helper(*x)
    }
}
#[target_feature(enable = "avx2")]
#[inline(never)]
fn by_closure(xs: &[i32; 8], k: i32) -> i32 {
    let v = unsafe { _mm256_loadu_si256(xs.as_ptr().cast()) };
    let each = |w: __m256i| _mm256_add_epi32(w, _mm256_set1_epi32(k));
    let out: [i32; 8] = unsafe { std::mem::transmute(each(each(v))) };
    out.iter().fold(0, |a, &b| a.wrapping_mul(31).wrapping_add(b))
}
#[target_feature(enable = "avx2")]
fn position_wide(xs: &[u8], x: u8) -> Option<usize> {
    let mut at = 0;
    while at + 32 <= xs.len() {
        let v = unsafe { _mm256_loadu_si256(xs.as_ptr().add(at).cast()) };
        let m = _mm256_movemask_epi8(_mm256_cmpeq_epi8(v, _mm256_set1_epi8(x as i8)));
        if m != 0 {
            return Some(at + m.trailing_zeros() as usize);
        }
        at += 32;
    }
    position_plain(&xs[at..], x).map(|k| k + at)
}
fn position_plain(xs: &[u8], x: u8) -> Option<usize> {
    xs.iter().position(|&y| y == x)
}
// Each way in the branch that asks for it: neither may be done before the question.
#[inline(never)]
fn position(xs: &[u8], x: u8) -> Option<usize> {
    if is_x86_feature_detected!("avx2") { unsafe { position_wide(xs, x) } } else { position_plain(xs, x) }
}
#[inline(never)]
fn low(xs: [u32; 8]) -> i32 {
    if is_x86_feature_detected!("avx2") {
        unsafe { wide_low(std::mem::transmute::<[u32; 8], __m256i>(xs)) }
    } else {
        (xs[0] as i32).wrapping_mul(xs[0] as i32)
    }
}

// Every lane by one number, which is known only once the standard library's function is here: that is
// one instruction, on any x86-64.
#[inline(never)]
fn known_shifts(x: __m128i) -> [__m128i; 8] {
    unsafe {
        [
            _mm_slli_epi16::<3>(x),
            _mm_slli_epi32::<11>(x),
            _mm_slli_epi64::<45>(x),
            _mm_srli_epi16::<15>(x),
            _mm_srli_epi32::<1>(x),
            _mm_srli_epi64::<63>(x),
            _mm_srai_epi16::<7>(x),
            _mm_srai_epi32::<31>(x),
        ]
    }
}
// By the lowest word of another vector: known and more than a lane has bits, or not known.
#[inline(never)]
fn counted_shifts(x: __m128i, n: i64) -> [__m128i; 12] {
    unsafe {
        let (n, over) = (_mm_cvtsi64_si128(n), _mm_cvtsi32_si128(70));
        [
            _mm_sll_epi16(x, n), _mm_sll_epi32(x, n), _mm_sll_epi64(x, n), _mm_srl_epi16(x, n), _mm_srl_epi32(x, n), _mm_srl_epi64(x, n),
            _mm_sra_epi16(x, n), _mm_sra_epi32(x, n), _mm_sll_epi16(x, over), _mm_srl_epi64(x, over), _mm_sra_epi16(x, over), _mm_sra_epi32(x, over),
        ]
    }
}

fn main() {
    for x in [0x8123_4567_89ab_cdef_7edc_ba98_f654_3210u128, 0x0001_8000_7fff_ffff_ffff_ffff_0000_0001] {
        let x: __m128i = unsafe { std::mem::transmute(hide(x)) };
        println!("{:x?}", unsafe { std::mem::transmute::<_, [u128; 8]>(known_shifts(x)) });
        for n in [0, 5, 15, 16, 40, 64, i64::MIN] {
            println!("{:x?}", unsafe { std::mem::transmute::<_, [u128; 12]>(counted_shifts(x, hide(n))) });
        }
    }
    let bytes: Vec<u8> = (0..200u32).map(|k| (k * 7 % 251) as u8).collect();
    for x in [0, 7, 100, 250, 251, 255] {
        assert_eq!(position(hide(&bytes), x), bytes.iter().position(|&y| y == x));
    }
    for k in [0u32, 5, 70000] {
        println!("{}", low(hide([k; 8])));
    }
    let mut plainly: Vec<f32> = (0..77).map(|k| k as f32 / 3.0).collect();
    let mut wide = plainly.clone();
    scaled_plainly(hide(&mut plainly));
    println!("{:?}", plainly.iter().map(|x| x.to_bits() as u64).sum::<u64>());
    println!("{}", plain_sum(plain_make(hide(9)), &unsafe { std::mem::transmute([1.0f64, 2.0, 3.0, 4.5]) }, 3));
    if !(is_x86_feature_detected!("avx2") && is_x86_feature_detected!("bmi2") && is_x86_feature_detected!("fma")) {
        return;
    }
    unsafe {
        scaled(hide(&mut wide));
        assert_eq!(plainly, wide);
        let (a, b) = (plain_make(hide(3)), plain_make(hide(1000)));
        println!("{:?}", words(add(a, b, 7)));
        let through: unsafe fn(__m256i, __m256i, i32) -> __m256i = hide(add);
        println!("{:?}", words(through(b, a, -7)));
        let (x, y) = mixed(std::mem::transmute([1.0f64, 2.0, 3.0, 4.0]), std::mem::transmute([0.5f64, 1.5, 2.5, 3.5]), hide(0x123456789abcdef0));
        println!("{:?} {y:x}", std::mem::transmute::<__m256d, [f64; 4]>(x));
        println!("{:?}", in_c(a, b));
        let table: [u32; 64] = std::array::from_fn(|k| (k * k + 3) as u32);
        println!("{:?}", over_calls(hide(&table)));
        println!("{}", by_closure(hide(&[1, -2, 3, -4, 5, -6, 7, -8]), hide(11)));
        println!("{}", wide_low(a));
    }
}
// Its caller must have what a register of 32 bytes needs.
#[target_feature(enable = "avx2")]
fn in_c(a: __m256i, b: __m256i) -> [u32; 8] {
    words(by_c(a, _mm256_castsi256_ps(b), hide(5)))
}
