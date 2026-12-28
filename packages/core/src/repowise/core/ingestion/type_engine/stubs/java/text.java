package java.lang;

import java.io.PrintStream;
import java.io.Serializable;
import java.nio.charset.Charset;
import java.util.Locale;
import java.util.Map;
import java.util.stream.IntStream;
import java.util.stream.Stream;

public final class String implements CharSequence, Comparable<String>, Serializable {
  public static String format(String form, Object... args);
  public static String join(CharSequence between, CharSequence... parts);
  public static String join(CharSequence between, Iterable<? extends CharSequence> parts);
  public static String valueOf(Object o);
  public static String valueOf(char[] chars);
  public int length();
  public char charAt(int at);
  public int codePointAt(int at);
  public int indexOf(String s);
  public int indexOf(int c);
  public int lastIndexOf(String s);
  public int lastIndexOf(int c);
  public boolean isEmpty();
  public boolean isBlank();
  public boolean contains(CharSequence s);
  public boolean startsWith(String s);
  public boolean endsWith(String s);
  public boolean equalsIgnoreCase(String s);
  public boolean matches(String pattern);
  public int compareTo(String s);
  public String substring(int from);
  public String substring(int from, int to);
  public CharSequence subSequence(int from, int to);
  public String replace(CharSequence a, CharSequence b);
  public String replace(char a, char b);
  public String replaceAll(String pattern, String by);
  public String replaceFirst(String pattern, String by);
  public String concat(String s);
  public String repeat(int times);
  public String trim();
  public String strip();
  public String intern();
  public String formatted(Object... args);
  public String toLowerCase();
  public String toLowerCase(Locale l);
  public String toUpperCase();
  public String toUpperCase(Locale l);
  public String[] split(String pattern);
  public String[] split(String pattern, int limit);
  public char[] toCharArray();
  public byte[] getBytes();
  public byte[] getBytes(Charset c);
  public byte[] getBytes(String c);
  public IntStream chars();
  public Stream<String> lines();
}
public final class StringBuilder implements CharSequence, Appendable, Serializable, Comparable<StringBuilder> {
  public StringBuilder append(Object o);
  public StringBuilder insert(int at, Object o);
  public StringBuilder reverse();
  public StringBuilder replace(int from, int to, String s);
  public StringBuilder delete(int from, int to);
  public StringBuilder deleteCharAt(int at);
  public String substring(int from);
  public String substring(int from, int to);
  public int indexOf(String s);
  public int length();
  public char charAt(int at);
}
public final class StringBuffer implements CharSequence, Appendable, Serializable, Comparable<StringBuffer> {
  public StringBuffer append(Object o);
  public StringBuffer insert(int at, Object o);
  public String substring(int from, int to);
  public int length();
  public char charAt(int at);
}
public final class System {
  public static final PrintStream out, err;
  public static long currentTimeMillis();
  public static long nanoTime();
  public static int identityHashCode(Object o);
  public static String getProperty(String name);
  public static String getProperty(String name, String other);
  public static String getenv(String name);
  public static Map<String, String> getenv();
  public static String lineSeparator();
}
