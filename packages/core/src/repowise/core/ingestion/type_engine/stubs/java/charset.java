package java.nio.charset;

public abstract class Charset implements Comparable<Charset> { public static Charset forName(String n); public static Charset defaultCharset(); public String name(); public String displayName(); }
public final class StandardCharsets { public static final Charset UTF_8, UTF_16, UTF_16BE, UTF_16LE, US_ASCII, ISO_8859_1; }
