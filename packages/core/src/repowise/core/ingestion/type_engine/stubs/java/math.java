package java.math;

public class BigInteger extends Number implements Comparable<BigInteger> {
  public static final BigInteger ZERO, ONE, TEN;
  public static BigInteger valueOf(long v);
  public BigInteger add(BigInteger b);
  public BigInteger subtract(BigInteger b);
  public BigInteger multiply(BigInteger b);
  public BigInteger divide(BigInteger b);
  public BigInteger negate();
  public int bitLength();
  public byte[] toByteArray();
}
public class BigDecimal extends Number implements Comparable<BigDecimal> {
  public static final BigDecimal ZERO, ONE, TEN;
  public static BigDecimal valueOf(long v);
  public static BigDecimal valueOf(double v);
  public BigDecimal add(BigDecimal b);
  public BigDecimal subtract(BigDecimal b);
  public BigDecimal multiply(BigDecimal b);
  public BigDecimal divide(BigDecimal b);
  public BigDecimal negate();
  public BigDecimal setScale(int n);
  public int scale();
  public BigInteger toBigInteger();
  public String toPlainString();
}
public final class MathContext implements java.io.Serializable {}
public enum RoundingMode { UP, DOWN, CEILING, FLOOR, HALF_UP, HALF_DOWN, HALF_EVEN }
