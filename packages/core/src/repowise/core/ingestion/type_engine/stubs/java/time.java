package java.time;

import java.io.Serializable;
import java.time.temporal.*;
import java.time.chrono.*;
import java.time.format.DateTimeFormatter;

public final class Instant implements Temporal, TemporalAdjuster, Comparable<Instant>, Serializable { public static Instant now(); public static Instant ofEpochMilli(long n); public static Instant ofEpochSecond(long n); public static Instant parse(CharSequence s); public long toEpochMilli(); public long getEpochSecond(); public boolean isAfter(Instant b); public boolean isBefore(Instant b); public ZonedDateTime atZone(ZoneId z); public Instant plus(TemporalAmount a); public Instant minus(TemporalAmount a); }
public final class Duration implements TemporalAmount, Comparable<Duration>, Serializable { public static Duration ofMillis(long n); public static Duration ofSeconds(long n); public static Duration ofMinutes(long n); public static Duration ofHours(long n); public static Duration ofDays(long n); public static Duration between(Temporal a, Temporal b); public static Duration parse(CharSequence s); public long toMillis(); public long getSeconds(); public long toSeconds(); public long toNanos(); public int getNano(); public Duration multipliedBy(long n); public Duration dividedBy(long n); public Duration negated(); public Duration abs(); public boolean isZero(); public boolean isNegative(); public Duration plusMillis(long n); public Duration plusSeconds(long n); public Duration minusMillis(long n); public Duration minusSeconds(long n); public long toMinutes(); public long toHours(); public long toDays(); public Duration plus(Duration b); public Duration minus(Duration b); }
public final class Period implements TemporalAmount, Serializable { public static Period of(int y, int m, int d); public static Period ofDays(int n); }
public final class LocalDate implements Temporal, TemporalAdjuster, ChronoLocalDate, Serializable { public static LocalDate now(); public static LocalDate of(int y, int m, int d); public static LocalDate parse(CharSequence s); public LocalDateTime atStartOfDay(); public LocalDate plusDays(long n); public LocalDate minusDays(long n); public int getYear(); public String format(DateTimeFormatter f); }
public final class LocalTime implements Temporal, TemporalAdjuster, Comparable<LocalTime>, Serializable { public static LocalTime now(); public static LocalTime of(int h, int m); public static LocalTime parse(CharSequence s); }
public final class LocalDateTime implements Temporal, TemporalAdjuster, ChronoLocalDateTime<LocalDate>, Serializable { public static LocalDateTime now(); public static LocalDateTime parse(CharSequence s); public LocalDate toLocalDate(); public LocalTime toLocalTime(); public ZonedDateTime atZone(ZoneId z); public String format(DateTimeFormatter f); }
public final class ZonedDateTime implements Temporal, ChronoZonedDateTime<LocalDate>, Serializable { public static ZonedDateTime now(); public static ZonedDateTime now(ZoneId z); public static ZonedDateTime parse(CharSequence s); public Instant toInstant(); public ZonedDateTime plus(TemporalAmount a); public ZonedDateTime minus(TemporalAmount a); public String format(DateTimeFormatter f); }
public final class OffsetDateTime implements Temporal, TemporalAdjuster, Comparable<OffsetDateTime>, Serializable { public static OffsetDateTime now(); public Instant toInstant(); }
public final class OffsetTime implements Temporal, TemporalAdjuster, Comparable<OffsetTime>, Serializable {}
public abstract class ZoneId implements Serializable { public static ZoneId of(String s); public static ZoneId systemDefault(); public String getId(); }
public final class ZoneOffset extends ZoneId implements TemporalAccessor, TemporalAdjuster, Comparable<ZoneOffset> { public static final ZoneOffset UTC; public int getTotalSeconds(); }
public final class Year implements Temporal, TemporalAdjuster, Comparable<Year>, Serializable {}
public final class YearMonth implements Temporal, TemporalAdjuster, Comparable<YearMonth>, Serializable {}
public final class MonthDay implements TemporalAccessor, TemporalAdjuster, Comparable<MonthDay>, Serializable {}
public enum DayOfWeek implements TemporalAccessor, TemporalAdjuster { MONDAY, TUESDAY, WEDNESDAY, THURSDAY, FRIDAY, SATURDAY, SUNDAY }
public enum Month implements TemporalAccessor, TemporalAdjuster { JANUARY, FEBRUARY, MARCH, APRIL, MAY, JUNE, JULY, AUGUST, SEPTEMBER, OCTOBER, NOVEMBER, DECEMBER }
public abstract class Clock { public Instant instant(); }
public class DateTimeException extends RuntimeException {}
