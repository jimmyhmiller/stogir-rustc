// Compare actual parser output including byte classes, flags, canonical
// ranges, extracted prefixes and error spans. Escape embedded line breaks.
use regex_syntax::{hir::literal::Extractor, ParserBuilder};
use std::io::{self, BufRead};

fn main() {
    let mut builder = ParserBuilder::new();
    builder.utf8(false);
    let extractor = Extractor::new();
    for line in io::stdin().lock().lines() {
        let pattern = line.unwrap();
        match builder.build().parse(&pattern) {
            Ok(hir) => println!("{:?} {:?}", hir.to_string(), extractor.extract(&hir)),
            Err(err) => println!("error {:?}", err.to_string()),
        }
    }
}
