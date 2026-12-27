package java.nio.file;

import java.io.File;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URI;
import java.util.stream.Stream;

public interface Path extends Comparable<Path>, Iterable<Path> {
  static Path of(String first, String... more);
  Path resolve(Path p);
  Path resolve(String s);
  Path resolveSibling(String s);
  Path relativize(Path p);
  Path normalize();
  Path getFileName();
  Path getParent();
  Path getRoot();
  Path toAbsolutePath();
  File toFile();
  URI toUri();
  boolean startsWith(Path p);
}
public final class Paths { public static Path get(String first, String... more); }
public interface CopyOption {}
public interface OpenOption {}
public enum LinkOption implements OpenOption, CopyOption { NOFOLLOW_LINKS }
public enum FileVisitOption { FOLLOW_LINKS }
public final class Files {
  public static boolean exists(Path p, LinkOption... how);
  public static boolean isDirectory(Path p, LinkOption... how);
  public static boolean isRegularFile(Path p, LinkOption... how);
  public static InputStream newInputStream(Path p, OpenOption... how);
  public static OutputStream newOutputStream(Path p, OpenOption... how);
  public static byte[] readAllBytes(Path p);
  public static String readString(Path p);
  public static Stream<Path> walk(Path p, FileVisitOption... how);
  public static Stream<Path> walk(Path p, int depth, FileVisitOption... how);
  public static Stream<Path> list(Path p);
  public static Stream<String> lines(Path p);
  public static Path createDirectories(Path p);
  public static long size(Path p);
}
