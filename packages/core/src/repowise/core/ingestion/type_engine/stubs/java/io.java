package java.io;

import java.nio.charset.Charset;
import java.nio.file.Path;
import java.util.stream.Stream;

public interface Serializable {}
public interface Externalizable extends Serializable {}
public interface Closeable extends AutoCloseable {}
public interface Flushable {}
public interface DataInput {}
public interface DataOutput {}
public interface ObjectInput extends DataInput, AutoCloseable {}
public interface ObjectOutput extends DataOutput, AutoCloseable {}

public abstract class InputStream implements Closeable { public int read(); public int read(byte[] into); public int read(byte[] into, int from, int n); public byte[] readAllBytes(); public int available(); }
public class ByteArrayInputStream extends InputStream { public ByteArrayInputStream(byte[] b) {} public ByteArrayInputStream(byte[] b, int from, int n) {} }
public class InterruptedIOException extends IOException {}
public class FileInputStream extends InputStream {}
public class ObjectInputStream extends InputStream implements ObjectInput { public Object readObject(); }
public class FilterInputStream extends InputStream {}
public class BufferedInputStream extends FilterInputStream {}
public class DataInputStream extends FilterInputStream implements DataInput {}
public abstract class OutputStream implements Closeable, Flushable { public void write(int b); public void write(byte[] b); public void write(byte[] b, int from, int n); }
public class ByteArrayOutputStream extends OutputStream { public byte[] toByteArray(); public int size(); public String toString(String c); public String toString(Charset c); }
public class FileOutputStream extends OutputStream {}
public class ObjectOutputStream extends OutputStream implements ObjectOutput { public void writeObject(Object o); }
public class FilterOutputStream extends OutputStream {}
public class BufferedOutputStream extends FilterOutputStream {}
public class DataOutputStream extends FilterOutputStream implements DataOutput {}
public class PrintStream extends FilterOutputStream implements Appendable { public PrintStream append(CharSequence s); public PrintStream printf(String form, Object... args); }

public abstract class Reader implements Readable, Closeable { public int read(); public int read(char[] into); public int read(char[] into, int from, int n); }
public class InputStreamReader extends Reader {}
public class FileReader extends InputStreamReader {}
public class StringReader extends Reader { public StringReader(String s) {} }
public class CharArrayReader extends Reader {}
public class BufferedReader extends Reader { public String readLine(); public Stream<String> lines(); }
public abstract class Writer implements Appendable, Closeable, Flushable {
  public Writer append(CharSequence s);
  public void write(int c);
  public void write(String s);
  public void write(char[] c);
  public void write(String s, int from, int n);
  public void write(char[] c, int from, int n);
}
public class OutputStreamWriter extends Writer {}
public class FileWriter extends OutputStreamWriter {}
public class BufferedWriter extends Writer {}
public class StringWriter extends Writer { public StringBuffer getBuffer(); }
public class CharArrayWriter extends Writer {}
public class PrintWriter extends Writer { public PrintWriter printf(String form, Object... args); }

public class File implements Serializable, Comparable<File> {
  public static final String separator;
  public File(String path) {}
  public File(String around, String name) {}
  public File(File around, String name) {}
  public String getName();
  public String getPath();
  public String getAbsolutePath();
  public String getCanonicalPath();
  public String getParent();
  public File getParentFile();
  public File getAbsoluteFile();
  public File getCanonicalFile();
  public File[] listFiles();
  public String[] list();
  public Path toPath();
  public java.net.URI toURI();
  public boolean exists();
  public long length();
}
public class IOException extends Exception {}
public class EOFException extends IOException {}
public class FileNotFoundException extends IOException {}
public class UncheckedIOException extends RuntimeException { public IOException getCause(); }
public class UnsupportedEncodingException extends IOException {}
public class ObjectStreamException extends IOException {}
