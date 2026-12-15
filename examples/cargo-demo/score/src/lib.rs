#[inline(never)]
pub fn score(xs: &[u32], seed: u64) -> u64 {
    let mut x = seed;
    for &n in xs {
        x = (x ^ (n as u64)).wrapping_mul(1099511628211);
    }
    x
}

#[inline(never)]
pub fn tally(xs: &[u32]) -> u64 {
    let mut total = 0_u64;
    for &n in xs {
        total = total.wrapping_add(match n % 5 {
            0 => 9,
            1 => 16,
            2 => 25,
            3 => 36,
            _ => 49,
        });
    }
    total
}
