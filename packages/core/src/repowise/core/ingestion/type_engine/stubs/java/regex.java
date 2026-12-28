package java.util.regex;

public final class Pattern implements java.io.Serializable {
  public static Pattern compile(String p);
  public static Pattern compile(String p, int how);
  public static String quote(String s);
  public static boolean matches(String p, CharSequence s);
  public Matcher matcher(CharSequence s);
  public String pattern();
  public String[] split(CharSequence s);
}
public interface MatchResult { String group(); String group(int n); int start(); int end(); }
public final class Matcher implements MatchResult {
  public String group(String n);
  public boolean find();
  public boolean matches();
  public boolean lookingAt();
  public int groupCount();
  public String replaceAll(String by);
}
