package java.net;

import java.io.InputStream;
import java.io.Serializable;

public final class URL implements Serializable { public URL(String s) {} public String getHost(); public String getPath(); public String getProtocol(); public String getQuery(); public String toExternalForm(); public URI toURI(); public InputStream openStream(); }
public final class URI implements Comparable<URI>, Serializable { public URI(String s) {} public static URI create(String s); public String getHost(); public String getPath(); public String getScheme(); public URL toURL(); public String toASCIIString(); }
public class InetAddress implements Serializable { public String getHostAddress(); public String getHostName(); }
public abstract class SocketAddress implements Serializable {}
public class InetSocketAddress extends SocketAddress { public String getHostName(); public String getHostString(); public int getPort(); public InetAddress getAddress(); }
public class Proxy { public SocketAddress address(); }
public abstract class URLConnection { public InputStream getInputStream(); public java.io.OutputStream getOutputStream(); public String getContentType(); public int getContentLength(); public String getHeaderField(String name); public URL getURL(); }
public abstract class HttpURLConnection extends URLConnection { public int getResponseCode(); public String getResponseMessage(); public InputStream getErrorStream(); public String getRequestMethod(); }
public class URLEncoder { public static String encode(String s, String set); public static String encode(String s, java.nio.charset.Charset set); }
public class URLDecoder { public static String decode(String s, String set); public static String decode(String s, java.nio.charset.Charset set); }
public class URLClassLoader extends java.security.SecureClassLoader implements java.io.Closeable {}
public class SocketException extends java.io.IOException {}
public class ConnectException extends SocketException {}
public class UnknownHostException extends java.io.IOException {}
public class SocketTimeoutException extends java.io.InterruptedIOException {}
public class MalformedURLException extends java.io.IOException {}
public class URISyntaxException extends Exception {}
