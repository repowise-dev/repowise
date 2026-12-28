package java.lang;

import java.io.Serializable;

public class Number implements Serializable {
  public int intValue();
  public long longValue();
  public float floatValue();
  public double doubleValue();
  public short shortValue();
  public byte byteValue();
}
public final class Byte extends Number implements Comparable<Byte> {
  public static Byte valueOf(byte v);
  public static byte parseByte(String s);
}
public final class Short extends Number implements Comparable<Short> {
  public static Short valueOf(short v);
  public static short parseShort(String s);
}
public final class Integer extends Number implements Comparable<Integer> {
  public static final int MAX_VALUE, MIN_VALUE;
  public static Integer valueOf(int v);
  public static Integer valueOf(String s);
  public static int parseInt(String s);
  public static int parseInt(String s, int radix);
  public static String toString(int v);
  public static String toString(int v, int radix);
  public static String toHexString(int v);
  public static String toBinaryString(int v);
  public static String toOctalString(int v);
  public static int compare(int a, int b);
}
public final class Long extends Number implements Comparable<Long> {
  public static final long MAX_VALUE, MIN_VALUE;
  public static Long valueOf(long v);
  public static Long valueOf(String s);
  public static long parseLong(String s);
  public static String toString(long v);
  public static String toString(long v, int radix);
  public static String toHexString(long v);
  public static String toBinaryString(long v);
  public static int compare(long a, long b);
}
public final class Float extends Number implements Comparable<Float> {
  public static final float MAX_VALUE, MIN_VALUE, NaN, POSITIVE_INFINITY, NEGATIVE_INFINITY;
  public static Float valueOf(float v);
  public static Float valueOf(String s);
  public static float parseFloat(String s);
}
public final class Double extends Number implements Comparable<Double> {
  public static final double MAX_VALUE, MIN_VALUE, NaN, POSITIVE_INFINITY, NEGATIVE_INFINITY;
  public static Double valueOf(double v);
  public static Double valueOf(String s);
  public static double parseDouble(String s);
}
public final class Boolean implements Comparable<Boolean>, Serializable {
  public static final Boolean TRUE, FALSE;
  public static Boolean valueOf(boolean v);
  public static Boolean valueOf(String s);
  public static boolean parseBoolean(String s);
  public boolean booleanValue();
}
public final class Character implements Comparable<Character>, Serializable {
  public static Character valueOf(char c);
  public static String toString(char c);
  public static int getNumericValue(char c);
  public static int getNumericValue(int c);
  public static boolean isDigit(char c);
  public static boolean isDigit(int c);
  public static boolean isLetter(char c);
  public static boolean isLetter(int c);
  public static boolean isLetterOrDigit(char c);
  public static boolean isLetterOrDigit(int c);
  public static boolean isWhitespace(char c);
  public static boolean isWhitespace(int c);
  public static boolean isUpperCase(char c);
  public static boolean isUpperCase(int c);
  public static boolean isLowerCase(char c);
  public static boolean isLowerCase(int c);
  public static char[] toChars(int point);
  public static char toUpperCase(char c);
  public static int toUpperCase(int c);
  public static char toLowerCase(char c);
  public static int toLowerCase(int c);
  public char charValue();
}
public final class Void {}
public final class Math {
  public static int max(int a, int b);
  public static long max(long a, long b);
  public static float max(float a, float b);
  public static double max(double a, double b);
  public static int min(int a, int b);
  public static long min(long a, long b);
  public static float min(float a, float b);
  public static double min(double a, double b);
  public static int abs(int a);
  public static long abs(long a);
  public static float abs(float a);
  public static double abs(double a);
  public static int floorMod(int a, int b);
  public static int floorMod(long a, int b);
  public static long floorMod(long a, long b);
  public static int floorDiv(int a, int b);
  public static long floorDiv(long a, int b);
  public static long floorDiv(long a, long b);
  public static float signum(float a);
  public static double signum(double a);
  public static double pow(double a, double b);
  public static double floor(double a);
  public static double ceil(double a);
  public static double sqrt(double a);
  public static long round(double a);
  public static int round(float a);
}
