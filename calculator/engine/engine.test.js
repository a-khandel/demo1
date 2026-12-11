// Run with: node --test   (from calculator/engine)

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { evaluate, formatNumber, CalcError, FUNCTION_NAMES, CONSTANTS } from './index.js';

const ev = (expr, opts) => evaluate(expr, opts);
const close = (actual, expected, eps = 1e-12) =>
  assert.ok(Math.abs(actual - expected) <= eps, `${actual} ≉ ${expected}`);

function throwsCalc(expr, pattern, opts) {
  assert.throws(() => evaluate(expr, opts), (err) => {
    assert.ok(err instanceof CalcError, `expected CalcError, got ${err}`);
    if (pattern) assert.match(err.message, pattern);
    return true;
  });
}

test('arithmetic and precedence', () => {
  assert.equal(ev('1 + 2 * 3'), 7);
  assert.equal(ev('(1 + 2) * 3'), 9);
  assert.equal(ev('10 - 4 - 3'), 3);
  assert.equal(ev('8 / 4 / 2'), 1);
  assert.equal(ev('2 ^ 3 ^ 2'), 512);
  assert.equal(ev('2 ** 10'), 1024);
  assert.equal(ev('1.5e3 + .5'), 1500.5);
});

test('unary minus binds looser than ^', () => {
  assert.equal(ev('-2^2'), -4);
  assert.equal(ev('(-2)^2'), 4);
  assert.equal(ev('2^-1'), 0.5);
  assert.equal(ev('--3'), 3);
  assert.equal(ev('3 - -3'), 6);
});

test('implicit multiplication', () => {
  close(ev('2pi'), 2 * Math.PI);
  assert.equal(ev('3(4 + 1)'), 15);
  assert.equal(ev('(1 + 2)(3 + 4)'), 21);
  assert.equal(ev('2√9'), 6);
  assert.equal(ev('2x^2', { vars: { x: 3 } }), 18);
  assert.equal(ev('x(4)', { vars: { x: 3 } }), 12);
  throwsCalc('2 3', /Unexpected/);
});

test('postfix factorial, percent, and mod', () => {
  assert.equal(ev('5!'), 120);
  assert.equal(ev('0!'), 1);
  assert.equal(ev('3!!'), 720);
  assert.equal(ev('-3!'), -6);
  close(ev('0.5!'), Math.sqrt(Math.PI) / 2);
  assert.equal(ev('50%'), 0.5);
  assert.equal(ev('200 * 15%'), 30);
  assert.equal(ev('10 mod 3'), 1);
  assert.equal(ev('-7 mod 3'), 2);
  throwsCalc('(-1)!', /negative/);
  throwsCalc('171!', /too large/);
});

test('unicode calculator keys', () => {
  assert.equal(ev('6 × 7'), 42);
  assert.equal(ev('9 ÷ 3'), 3);
  assert.equal(ev('5 − 8'), -3);
  close(ev('π'), Math.PI);
  assert.equal(ev('√16'), 4);
});

test('floating point noise is cleaned', () => {
  assert.equal(ev('0.1 + 0.2'), 0.3);
  assert.equal(ev('sin(pi)'), 0);
  assert.equal(ev('cos(pi / 2)'), 0);
  assert.ok(!Object.is(ev('-0'), -0));
});

test('angle modes', () => {
  const deg = { angle: 'deg' };
  assert.equal(ev('sin(30)', deg), 0.5);
  assert.equal(ev('cos(60)', deg), 0.5);
  assert.equal(ev('tan(45)', deg), 1);
  assert.equal(ev('asin(1)', deg), 90);
  assert.equal(ev('atan2(1, 1)', deg), 45);
  close(ev('asin(1)'), Math.PI / 2);
  close(ev('sin(30)'), Math.sin(30));
  throwsCalc('tan(90)', /undefined/, deg);
  throwsCalc('1', /angle mode/, { angle: 'grad' });
});

test('functions', () => {
  assert.equal(ev('sqrt(16)'), 4);
  assert.equal(ev('cbrt(27)'), 3);
  assert.equal(ev('root(-8, 3)'), -2);
  assert.equal(ev('ln(e)'), 1);
  assert.equal(ev('log(1000)'), 3);
  assert.equal(ev('log(8, 2)'), 3);
  assert.equal(ev('log2(1024)'), 10);
  assert.equal(ev('abs(-4)'), 4);
  assert.equal(ev('round(3.14159, 2)'), 3.14);
  assert.equal(ev('floor(-1.5)'), -2);
  assert.equal(ev('max(1, 7, 3)'), 7);
  assert.equal(ev('min(4, -2)'), -2);
  assert.equal(ev('hypot(3, 4)'), 5);
  assert.equal(ev('gcd(12, 18)'), 6);
  assert.equal(ev('lcm(4, 6)'), 12);
  assert.equal(ev('nCr(52, 5)'), 2598960);
  assert.equal(ev('nPr(5, 2)'), 20);
  assert.equal(ev('fact(6)'), 720);
  assert.ok(FUNCTION_NAMES.includes('sin'));
  assert.equal(CONSTANTS.tau, 2 * Math.PI);
});

test('variables, ans, and assignment', () => {
  const vars = {};
  assert.equal(ev('x = 2 + 3', { vars }), 5);
  assert.equal(vars.x, 5);
  assert.equal(ev('y = x^2', { vars }), 25);
  vars.ans = 10;
  assert.equal(ev('ans / 2', { vars }), 5);
  throwsCalc('ans', /No previous answer/);
  throwsCalc('z + 1', /Unknown variable "z"/);
  throwsCalc('pi = 3', /Cannot assign/);
  throwsCalc('sin = 3', /Cannot assign/);
});

test('error messages and positions', () => {
  const at = (expr) => {
    try {
      evaluate(expr);
    } catch (err) {
      return [err.message, err.position];
    }
    assert.fail(`${expr} did not throw`);
  };
  assert.deepEqual(at(''), ['Empty expression', 0]);
  assert.deepEqual(at('(1 + 2'), ['Missing ")"', 6]);
  assert.deepEqual(at('1 + 2)'), ['Unmatched ")"', 5]);
  assert.deepEqual(at('1 +'), ['Incomplete expression', 3]);
  assert.deepEqual(at('2 $ 3'), ['Unexpected character "$"', 2]);
  assert.deepEqual(at('1 / 0'), ['Division by zero', 4]);
  assert.deepEqual(at('1.2.3'), ['Invalid number', 0]);
  assert.equal(at('sqrt(-1)')[0], 'Math domain error');
  assert.equal(at('asin(2)')[0], 'Math domain error');
  assert.equal(at('ln(0)')[0], 'Result is undefined or too large');
  assert.equal(at('10^400')[0], 'Result is undefined or too large');
  assert.equal(at('sin')[0], 'sin needs parentheses, e.g. sin(…)');
  assert.equal(at('foo(1)')[0], 'Unknown function "foo"');
  assert.equal(at('sin(1, 2)')[0], 'sin takes 1 argument');
  assert.equal(at('log()')[0], 'log takes 1–2 arguments');
  // Errors raised inside a function point at the call.
  assert.deepEqual(at('1 + tan(pi / 2)'), ['tan is undefined here', 4]);
});

test('formatNumber', () => {
  assert.equal(formatNumber(0), '0');
  assert.equal(formatNumber(42), '42');
  assert.equal(formatNumber(1 / 3), '0.333333333333');
  assert.equal(formatNumber(-2.5), '-2.5');
  assert.equal(formatNumber(1e20), '1e+20');
  assert.equal(formatNumber(1.5e-12), '1.5e-12');
  assert.equal(formatNumber(123456789012), '123456789012');
});
