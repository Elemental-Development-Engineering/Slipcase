use std::fmt;

pub trait State: Copy + Eq + fmt::Debug + 'static {
    const INITIAL: Self;
    fn allowed_next(self) -> &'static [Self];
    fn can_transition(self, to: Self) -> bool {
        self.allowed_next().contains(&to)
    }
}

#[derive(Debug, PartialEq, Eq)]
pub struct TransitionError<S> {
    pub from: S,
    pub to: S,
}
impl<S: State> fmt::Display for TransitionError<S> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "invalid transition from {:?} to {:?}",
            self.from, self.to
        )
    }
}
impl<S: State> std::error::Error for TransitionError<S> {}

pub struct StateMachine<S: State>(S);
impl<S: State> Default for StateMachine<S> {
    fn default() -> Self {
        Self(S::INITIAL)
    }
}
impl<S: State> StateMachine<S> {
    pub fn state(&self) -> S {
        self.0
    }
    pub fn transition(&mut self, next: S) -> Result<(), TransitionError<S>> {
        if !self.0.can_transition(next) {
            return Err(TransitionError {
                from: self.0,
                to: next,
            });
        }
        self.0 = next;
        Ok(())
    }
}

// The first row is the entry state. Each row is the complete set of legal successors.
macro_rules! states {
    ($name:ident { $first:ident => [$($first_next:ident),*], $($state:ident => [$($next:ident),*]),+ $(,)? }) => {
        #[derive(Clone, Copy, Debug, Eq, PartialEq)]
        pub enum $name { $first, $($state),+ }
        impl State for $name {
            const INITIAL: Self = Self::$first;
            fn allowed_next(self) -> &'static [Self] {
                match self {
                    Self::$first => &[$(Self::$first_next),*],
                    $(Self::$state => &[$(Self::$next),*]),+
                }
            }
        }
        impl $name {
            pub const ALL: &'static [Self] = &[Self::$first, $(Self::$state),+];
            pub fn allowed_next(self) -> &'static [Self] { State::allowed_next(self) }
            pub fn can_transition(self, to: Self) -> bool { State::can_transition(self,to) }
        }
    };
}

states!(RestoreState {
    Preflight => [VerifyOnly, StopServer, Failed],
    VerifyOnly => [Completed, Refused, Failed],
    StopServer => [ApplyAtomicSwap, Failed],
    ApplyAtomicSwap => [StartServer, Refused, Failed],
    StartServer => [Completed, Refused, Failed],
    Completed => [], Refused => [], Failed => [],
});
states!(UpdateState {
    Preflight => [FetchVerifyRelease, Failed],
    FetchVerifyRelease => [BackupCurrent, SwapCompose, Failed],
    BackupCurrent => [SwapCompose, Failed],
    SwapCompose => [PullOrLoadImage, Failed],
    PullOrLoadImage => [Restart, Failed],
    Restart => [Ready, Failed],
    Ready => [], Failed => [],
});
states!(UninstallState {
    Preflight => [Confirm, Failed],
    Confirm => [StopAndRemove, Failed],
    StopAndRemove => [DeleteData, Completed, Failed],
    DeleteData => [Completed, Failed],
    Completed => [], Failed => [],
});

#[cfg(test)]
mod tests {
    use super::*;
    // Independent adjacency matrices in declaration order. Check the enforcer and
    // that a rejected transition preserves the original state for every pair.
    fn exhaustive<S: State>(states: &[S], rows: &[&str]) {
        assert_eq!(rows.len(), states.len());
        for (&from, row) in states.iter().zip(rows) {
            assert_eq!(row.len(), states.len());
            for (&to, bit) in states.iter().zip(row.bytes()) {
                let valid = bit == b'1';
                let mut machine = StateMachine(from);
                assert_eq!(
                    from.allowed_next().contains(&to),
                    valid,
                    "{from:?} -> {to:?}"
                );
                assert_eq!(from.can_transition(to), valid);
                assert_eq!(machine.transition(to).is_ok(), valid);
                assert_eq!(machine.state(), if valid { to } else { from });
            }
        }
    }
    #[test]
    fn restore_edges() {
        exhaustive(
            RestoreState::ALL,
            &[
                "01100001", "00000111", "00010001", "00001011", "00000111", "00000000", "00000000",
                "00000000",
            ],
        );
    }
    #[test]
    fn update_edges() {
        exhaustive(
            UpdateState::ALL,
            &[
                "01000001", "00110001", "00010001", "00001001", "00000101", "00000011", "00000000",
                "00000000",
            ],
        );
    }
    #[test]
    fn uninstall_edges() {
        exhaustive(
            UninstallState::ALL,
            &["010001", "001001", "000111", "000011", "000000", "000000"],
        );
    }
}
