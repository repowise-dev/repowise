package java.text;

import java.util.Date;

public abstract class Format implements java.io.Serializable, Cloneable { public final String format(Object o); }
public abstract class DateFormat extends Format { public final String format(Date d); public Date parse(String s); }
public class SimpleDateFormat extends DateFormat {}
public abstract class NumberFormat extends Format { public static NumberFormat getInstance(); public final String format(double v); public final String format(long v); }
public class DecimalFormat extends NumberFormat {}
public class MessageFormat extends Format { public static String format(String p, Object... args); }
public class ParsePosition { public ParsePosition(int at) {} public int getIndex(); }
public class ParseException extends Exception {}
