fn main() {
    let input = [17, 2343, 1, 81, 33, 255];
    let h = score::score(&input, 14695981039346656037);
    let t = score::tally(&input);
    println!("{h} {t}");
}
