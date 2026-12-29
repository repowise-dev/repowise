package java.nio;

public abstract class Buffer { public int position(); public int remaining(); public int limit(); public boolean hasRemaining(); }
public abstract class ByteBuffer extends Buffer implements Comparable<ByteBuffer> {
  public static ByteBuffer wrap(byte[] b);
  public static ByteBuffer allocate(int n);
  public byte get();
  public byte[] array();
}
public abstract class CharBuffer extends Buffer implements Comparable<CharBuffer>, Appendable, CharSequence, Readable {}
