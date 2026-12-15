// This target makes Cargo compile each dependency in the same release
// profile. The survey measures the dependency compilers, not this main.
fn main() {
    println!("Use rustc/bench/profile.py to see per-crate object emission times.");
}
