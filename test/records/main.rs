fn main() { let (a, b) = (ours::all(), llvm::all()); let (a, b) = (&raw const a as *const (), &raw const b as *const ());
  let want = llvm::call(b); println!("{} calls", want.len());
  for (n, got) in [("ours calls ours", ours::call(a)), ("ours calls LLVM", ours::call(b)), ("LLVM calls ours", llvm::call(a))] { let bad: Vec<_> = want.iter().zip(&got).filter(|(w, g)| w != g).collect(); println!("{n}: {} wrong", bad.len()); for (w, g) in bad.iter().take(6) { println!("  want {w}\n   got {g}") } } }
