package android.util;

public class Pair<F, S> { public final F first; public final S second; public Pair(F first, S second) {} public static <A, B> Pair<A, B> create(A a, B b); }
public class Log { public static int v(String tag, String text); public static int v(String tag, String text, Throwable cause); public static int d(String tag, String text); public static int d(String tag, String text, Throwable cause); public static int i(String tag, String text); public static int i(String tag, String text, Throwable cause); public static int w(String tag, String text); public static int w(String tag, String text, Throwable cause); public static int w(String tag, Throwable cause); public static int e(String tag, String text); public static int e(String tag, String text, Throwable cause); }
