import { describe, it, expect } from 'vitest';
import { ValueSum, sumValueToNumber } from './value-sum';

// A stand-in for Prisma.Decimal: what the sum reads is its decimal text.
const decimal = (text: string) => ({ toString: () => text });

describe('ValueSum (Issue #1473)', () => {
  it('adds decimals without binary rounding error', () => {
    const sum = new ValueSum().add(decimal('0.1')).add(decimal('0.2'));
    expect(sum.toString()).toBe('0.3');
    expect(sum.toNumber()).toBe(0.3);
  });

  it('adds values of different scales, integers and numbers', () => {
    expect(new ValueSum().add(decimal('10.50')).add(decimal('99.99')).add(decimal('20.00')).toString()).toBe('130.49');
    expect(new ValueSum().add(3).add(8).add(5).toNumber()).toBe(16);
    expect(new ValueSum().add(decimal('1.005')).add(2).toString()).toBe('3.005');
  });

  it('keeps the sign of negative values and of a negative total', () => {
    expect(new ValueSum().add(decimal('-12.5')).add(decimal('2.25')).toString()).toBe('-10.25');
    expect(new ValueSum().add(decimal('-0.5')).add(decimal('0.5')).toString()).toBe('0');
    expect(new ValueSum().add(-3).toNumber()).toBe(-3);
  });

  it('skips null and undefined, so a group of empty values is 0', () => {
    expect(new ValueSum().add(null).add(undefined).toNumber()).toBe(0);
    expect(new ValueSum().add(null).add(decimal('4.5')).toNumber()).toBe(4.5);
  });

  it('reads exponent notation, as a Decimal or a number may print', () => {
    expect(new ValueSum().add(decimal('1.5e-7')).add(decimal('1e2')).toString()).toBe('100.00000015');
    expect(new ValueSum().add(1e21).toString()).toBe('1000000000000000000000');
  });

  it('ignores a value that is not a number', () => {
    expect(new ValueSum().add('abc').add(Number.NaN).add(decimal('2')).toNumber()).toBe(2);
  });

  it('turns a groupBy _sum into a number, null being 0', () => {
    expect(sumValueToNumber(decimal('130.49'))).toBe(130.49);
    expect(sumValueToNumber(16)).toBe(16);
    expect(sumValueToNumber(null)).toBe(0);
  });
});
