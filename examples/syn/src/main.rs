//! Rust source parsed, walked and written back out.
use quote::ToTokens;
use syn::visit::{self, Visit};

const SOURCES: [&str; 4] = [
    include_str!("../../../test/frames.rs"),
    include_str!("../../../test/numeric.rs"),
    include_str!("../../../test/references.rs"),
    include_str!("../../../test/syntax.rs"),
];

#[derive(Default, Debug)]
struct Count { exprs: usize, types: usize, calls: usize }
impl<'a> Visit<'a> for Count {
    fn visit_expr(&mut self, e: &'a syn::Expr) { self.exprs += 1; self.calls += matches!(e, syn::Expr::Call(_) | syn::Expr::MethodCall(_)) as usize; visit::visit_expr(self, e) }
    fn visit_type(&mut self, t: &'a syn::Type) { self.types += 1; visit::visit_type(self, t) }
}

fn main() {
    let mut n = Count::default();
    let mut written = 0;
    for _ in 0..40 {
        for text in SOURCES {
            let file = syn::parse_file(text).expect("the source parses");
            n.visit_file(&file);
            written += file.to_token_stream().into_iter().count();
        }
    }
    println!("{n:?} {written}");
}
