package java.sql;

public interface Wrapper {}
public interface Connection extends Wrapper, AutoCloseable { Statement createStatement(); PreparedStatement prepareStatement(String s); DatabaseMetaData getMetaData(); }
public interface Statement extends Wrapper, AutoCloseable { ResultSet executeQuery(String s); int executeUpdate(String s); boolean execute(String s); ResultSet getResultSet(); }
public interface PreparedStatement extends Statement { ResultSet executeQuery(); int executeUpdate(); boolean execute(); }
public interface DatabaseMetaData extends Wrapper {}
public interface ResultSet extends Wrapper, AutoCloseable { boolean next(); String getString(int at); String getString(String name); int getInt(int at); int getInt(String name); long getLong(int at); long getLong(String name); boolean getBoolean(int at); boolean getBoolean(String name); double getDouble(int at); double getDouble(String name); Object getObject(int at); Object getObject(String name); byte[] getBytes(int at); byte[] getBytes(String name); Timestamp getTimestamp(int at); Timestamp getTimestamp(String name); Date getDate(int at); Date getDate(String name); boolean wasNull(); }
public class Timestamp extends java.util.Date { public Timestamp(long at) {} public static Timestamp valueOf(String s); public static Timestamp valueOf(java.time.LocalDateTime t); public static Timestamp from(java.time.Instant t); public java.time.LocalDateTime toLocalDateTime(); }
public class Date extends java.util.Date { public Date(long at) {} public static Date valueOf(String s); public static Date valueOf(java.time.LocalDate d); public java.time.LocalDate toLocalDate(); }
public class SQLException extends Exception implements Iterable<Throwable> { public String getSQLState(); public int getErrorCode(); }
