# quanta-demo

Infrastructure test fixtures for QUANTA: Display, Wait (async), Fail and Random (seeded). It
registers through the public SDK only, the same way any third-party extension does.

Constant, Add, Multiply, Int to Float, Counter and Delay moved to `quanta-math` and
`quanta-state`. Their `quanta.demo.*` identifiers remain valid: the new nodes declare them as
aliases, so saved workflows load and are rewritten to the new identifiers.
