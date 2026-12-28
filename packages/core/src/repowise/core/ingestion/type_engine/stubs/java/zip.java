package java.util.zip;

import java.io.FilterInputStream;
import java.io.FilterOutputStream;
import java.io.InputStream;
import java.util.Enumeration;

public class ZipEntry implements ZipConstants, Cloneable { public ZipEntry(String name) {} public ZipEntry(ZipEntry other) {} public String getName(); public long getSize(); public long getTime(); public boolean isDirectory(); }
interface ZipConstants {}
public class ZipFile implements ZipConstants, java.io.Closeable { public ZipEntry getEntry(String name); public InputStream getInputStream(ZipEntry e); public Enumeration<? extends ZipEntry> entries(); public String getName(); public int size(); }
public class InflaterInputStream extends FilterInputStream {}
public class DeflaterOutputStream extends FilterOutputStream {}
public class ZipInputStream extends InflaterInputStream implements ZipConstants { public ZipEntry getNextEntry(); }
public class ZipOutputStream extends DeflaterOutputStream implements ZipConstants {}
public class GZIPInputStream extends InflaterInputStream {}
public class GZIPOutputStream extends DeflaterOutputStream {}
public class ZipException extends java.io.IOException {}
