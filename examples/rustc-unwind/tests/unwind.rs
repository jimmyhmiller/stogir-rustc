use rustc_unwind::{through_library, Events, Guard};
use std::panic::{catch_unwind, panic_any, resume_unwind, AssertUnwindSafe};

#[inline(never)]
fn fail(events: &Events) {
    let _guard = Guard(events, "callback");
    panic_any(0x51e7_u32);
}

#[test]
fn normal_return() {
    let events = Events::default();
    through_library(&events, |log| log.borrow_mut().push("callback"));
    assert_eq!(&*events.borrow(), &["callback", "returned", "library"]);
}

#[test]
fn panic_crosses_crates() {
    let events = Events::default();
    let payload = catch_unwind(AssertUnwindSafe(|| {
        let _guard = Guard(&events, "caller");
        through_library(&events, fail);
    }))
    .unwrap_err();
    assert_eq!(payload.downcast_ref::<u32>(), Some(&0x51e7));
    assert_eq!(&*events.borrow(), &["callback", "library", "caller"]);
}

#[test]
fn resumed_panic() {
    let events = Events::default();
    let payload = catch_unwind(AssertUnwindSafe(|| {
        let _guard = Guard(&events, "outer");
        let error = catch_unwind(AssertUnwindSafe(|| through_library(&events, fail))).unwrap_err();
        events.borrow_mut().push("caught");
        resume_unwind(error);
    }))
    .unwrap_err();
    assert_eq!(payload.downcast_ref::<u32>(), Some(&0x51e7));
    assert_eq!(
        &*events.borrow(),
        &["callback", "library", "caught", "outer"]
    );
}
