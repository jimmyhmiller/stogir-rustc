use std::cell::RefCell;

pub type Events = RefCell<Vec<&'static str>>;

pub struct Guard<'a>(pub &'a Events, pub &'static str);

impl Drop for Guard<'_> {
    fn drop(&mut self) {
        self.0.borrow_mut().push(self.1);
    }
}

// The unwinder must run the cleanup in this library before it reaches the
// caller's catch block. A non-generic callback keeps the two crates distinct.
#[inline(never)]
pub fn through_library(events: &Events, callback: fn(&Events)) {
    let _guard = Guard(events, "library");
    callback(events);
    events.borrow_mut().push("returned");
}
