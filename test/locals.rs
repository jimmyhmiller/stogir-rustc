use std::hint::black_box;

struct Position {
    x: u32,
    y: u64,
}

static ORIGIN: u32 = 11;

#[inline(never)]
fn measure(input: u64) -> u64 {
    let position = Position {
        x: black_box(ORIGIN),
        y: input + 2,
    };
    let total = u64::from(position.x) + position.y;
    black_box(total) // Break here with the argument, structure and sum in scope.
}

fn main() {
    assert_eq!(measure(black_box(29)), 42);
}
