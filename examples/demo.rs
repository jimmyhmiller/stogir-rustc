#[inline(never)]
pub fn score(xs: &[u32], seed: u64) -> u64 {
    let mut x = seed;
    for &n in xs {
        x = (x ^ (n as u64)).wrapping_mul(1099511628211);
    }
    x
}
fn main() {
    let input = [17, 2343, 1, 81, 33, 255];
    let h = score(&input, 14695981039346656037);
    println!("{h}");
}
