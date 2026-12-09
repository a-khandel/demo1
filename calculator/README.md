# Calculator

A scientific calculator: a pure expression engine plus a browser UI. No build step,
no dependencies — plain ES modules that run in the browser and in Node ≥ 18.

```
calculator/
  engine/
    index.js          public API (the only file the UI imports)
    tokenizer.js      string -> tokens
    parser.js         tokens -> AST (Pratt parser)
    evaluate.js       AST -> number
    format.js         number -> display string
    errors.js         CalcError + codes
    test/*.test.js    node:test suites   (run: node --test calculator/engine/test/)
  ui/
    index.html        layout + styles, loads app.js as <script type="module">
    app.js            input, preview, history, localStorage
```

The engine has no DOM access and no global state. Everything below is the contract
between the engine (steps 2–4) and the UI (steps 5–6); change it here first.

## API — `engine/index.js`

```js
export function evaluate(input, context?) -> Result
export function format(value, options?) -> string
export class CalcError extends Error { code; message; pos }
export const ERROR_CODES   // frozen object, keys listed below
export const FUNCTIONS     // frozen array of function names, for the keypad
export const CONSTANTS     // frozen array: ['pi', 'π', 'e']
```

### `evaluate(input, context)`

**Never throws.** Safe to call on every keystroke for live preview.

```js
context = {
  angleMode: 'rad',          // 'rad' | 'deg'          default 'rad'
  ans: 0,                    // value of `ans`         default 0
  vars: {},                  // { name: number }       default {}
}

Result =
  | { ok: true,  value: number, assigned?: string }
  | { ok: false, error: CalcError }
```

- `value` is always a finite number (non-finite results become an `OVERFLOW` or `DOMAIN` error).
- `context` is never mutated. For `x = 2 + 3` the result is `{ ok: true, value: 5, assigned: 'x' }`;
  the UI is responsible for storing `vars.x = 5` and for updating `ans` after a committed (Enter) evaluation.

### `format(value, options)`

```js
options = { precision: 12 }  // significant digits
```

- Rounds to `precision` significant digits, then strips trailing zeros: `0.1 + 0.2` → `"0.3"`, `2/3` → `"0.666666666667"`.
- `-0` → `"0"`.
- Plain notation when `1e-9 ≤ |v| < 1e12` (or `v === 0`); otherwise exponent notation
  as `mantissa + "e" + exponent` with explicit sign: `"1.5e+21"`, `"-2e-10"`.
- No thousands separators (the UI may add them for display only).
- Only finite numbers are passed in; behaviour for `NaN`/`Infinity` is unspecified.

### Errors

`CalcError` has `code` (one of the strings below), a human-readable `message`, and `pos`
(0-based character index into the input, or `null` when not tied to a location).

| code                 | when                                                        | example            |
|----------------------|-------------------------------------------------------------|--------------------|
| `EMPTY`              | input is empty or whitespace only                           | `""`               |
| `UNEXPECTED_END`     | input ends mid-expression                                   | `2 +`, `sin(`      |
| `UNEXPECTED_TOKEN`   | a token that can't appear here, or an unknown character    | `2 * * 3`, `2 $ 3` |
| `MISMATCHED_PAREN`   | unbalanced `)` (unclosed `(` is `UNEXPECTED_END`)          | `2 + 3)`           |
| `UNKNOWN_IDENTIFIER` | name is not a variable, constant, or function               | `foo + 1`          |
| `RESERVED_NAME`      | assigning to a function/constant/`ans`                      | `pi = 3`           |
| `DIV_BY_ZERO`        | division by zero                                            | `1/0`, `5/(2-2)`   |
| `DOMAIN`             | input outside a function's domain                           | `sqrt(-1)`, `ln(0)`, `3.5!`, `tan(90)` in deg |
| `OVERFLOW`           | result is not finite                                        | `10^400`, `171!`   |

UI convention for live preview: show nothing for `EMPTY` and `UNEXPECTED_END` (the user is
still typing); show the message for everything else, and use `pos` to highlight.

## Language

### Precedence (lowest → highest)

| level | operators                             | assoc | notes                                   |
|-------|---------------------------------------|-------|-----------------------------------------|
| 1     | `name = expr`                         | right | top level only                          |
| 2     | `+` `-`                               | left  |                                         |
| 3     | `*` `/` `×` `÷`, implicit multiplication | left | `1/2x` = `(1/2)*x`                     |
| 4     | unary `-` `+`                         | prefix| `-2^2` = `-4`                           |
| 5     | `^`                                   | right | `2^3^2` = `512`; `2^-1` = `0.5`         |
| 6     | postfix `!` `%`                       | postfix | `3!^2` = `36`                         |
| 7     | numbers, names, `( )`, function calls |       |                                         |

- `%` is postfix "divide by 100": `50%` = `0.5`, `200 * 10%` = `20`. No contextual `a + b%` rule.
- `!` requires a non-negative integer ≤ 170 (`DOMAIN` otherwise; `OVERFLOW` above 170).
- `−` (U+2212), `×`, `÷` are accepted as aliases for `-`, `*`, `/` so the keypad can insert them.

### Numbers

`12`, `1.5`, `.5`, `1e3`, `2.5E-4`. An `e`/`E` is an exponent only when followed by a digit
(optionally after `+`/`-`); otherwise it is the constant `e`, so `2e` = `2 * e`.

### Implicit multiplication

Inserted between adjacent operands: number/`)`/name/postfix-`!`/`%` followed by number/name/`(`.
Examples: `2pi`, `3(4+1)`, `(1+2)(3+4)`, `2sin(30)`, `5!2`. A name immediately followed by `(`
is a function call if it is in `FUNCTIONS`, otherwise implicit multiplication (`x(2)` = `x*2`).

### Names

Identifiers match `[A-Za-z_][A-Za-z0-9_]*` (plus `π`). Resolution order: `ans` → constants → `vars`.

- Constants: `pi`, `π`, `e`.
- `ans`: `context.ans`.
- Variables: anything in `context.vars`; assign with `name = expr`.
- Function and constant names and `ans` are reserved (`RESERVED_NAME` on assignment).

### Functions

Always called with parentheses and exactly one argument: `sin(30)`, not `sin 30`.

| name                    | notes                                                       |
|-------------------------|-------------------------------------------------------------|
| `sin` `cos` `tan`       | argument in degrees when `angleMode === 'deg'`              |
| `asin` `acos` `atan`    | result in degrees when `angleMode === 'deg'`; `asin(2)` → `DOMAIN` |
| `sqrt`                  | `DOMAIN` for negative input                                 |
| `ln`                    | natural log; `DOMAIN` for input ≤ 0                         |
| `log`                   | base 10; `DOMAIN` for input ≤ 0                             |
| `abs`                   |                                                             |

Trig cleanup: results of `sin`/`cos`/`tan` with `|v| < 1e-12` are returned as exactly `0`, so
`sin(180)` (deg) = `0`. `tan` is `DOMAIN` where its cosine snaps to 0 (`tan(90)` in deg).

## Examples (all `angleMode: 'deg'` unless noted)

| input            | result                         |
|------------------|--------------------------------|
| `2 + 3 * 4`      | `14`                           |
| `(2 + 3) * 4`    | `20`                           |
| `-3^2`           | `-9`                           |
| `2^3^2`          | `512`                          |
| `5! / 3!`        | `20`                           |
| `2pi`            | `6.28318530718` (formatted)    |
| `sin(30)`        | `0.5` (formatted)              |
| `sin(pi/2)` rad  | `1`                            |
| `log(1000)`      | `3`                            |
| `x = 4`          | `4`, `assigned: 'x'`           |
| `3x + ans` with `vars {x:4}, ans 2` | `14`        |
| `1/0`            | error `DIV_BY_ZERO`            |
| `2 * (3`         | error `UNEXPECTED_END`         |
