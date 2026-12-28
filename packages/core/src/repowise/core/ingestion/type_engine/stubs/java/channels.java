package java.nio.channels;

import java.io.Closeable;
import java.io.InputStream;
import java.io.OutputStream;

public interface Channel extends Closeable { boolean isOpen(); }
public interface ReadableByteChannel extends Channel {}
public interface WritableByteChannel extends Channel {}
public interface ByteChannel extends ReadableByteChannel, WritableByteChannel {}
public interface SeekableByteChannel extends ByteChannel { long position(); long size(); }
public interface InterruptibleChannel extends Channel {}
public final class Channels { public static InputStream newInputStream(ReadableByteChannel c); public static OutputStream newOutputStream(WritableByteChannel c); public static ReadableByteChannel newChannel(InputStream s); public static WritableByteChannel newChannel(OutputStream s); }
