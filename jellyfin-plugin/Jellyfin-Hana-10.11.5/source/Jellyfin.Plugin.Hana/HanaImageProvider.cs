using System.Net;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Entities.Movies;
using MediaBrowser.Controller.Providers;
using MediaBrowser.Model.Entities;
using MediaBrowser.Model.Providers;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.Hana;

/// <summary>Supplies poster and backdrop images from the scraper API.</summary>
public class HanaImageProvider(IHttpClientFactory clients, ILogger<HanaImageProvider> logger)
    : IRemoteImageProvider, IHasOrder
{
    /// <inheritdoc />
    public string Name => "Hana";

    /// <inheritdoc />
    public int Order => 10;

    /// <inheritdoc />
    public bool Supports(BaseItem item) => item is Movie;

    /// <inheritdoc />
    public IEnumerable<ImageType> GetSupportedImages(BaseItem item) => [ImageType.Primary, ImageType.Backdrop];

    /// <inheritdoc />
    public async Task<IEnumerable<RemoteImageInfo>> GetImages(BaseItem item, CancellationToken cancellationToken)
    {
        var config = Plugin.Instance?.Configuration;
        var id = HanaMetadataProvider.ExtractId(item);
        if (config is null || string.IsNullOrWhiteSpace(config.ScraperBaseUrl) || id is null)
        {
            return [];
        }

        using var http = clients.CreateClient();
        using var request = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        request.CancelAfter(TimeSpan.FromSeconds(Math.Max(5, config.TimeoutSeconds)));
        ScraperClient.Release? release;
        try
        {
            release = await ScraperClient.GetReleaseAsync(http, config.ScraperBaseUrl, id, request.Token).ConfigureAwait(false);
        }
        catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            logger.LogWarning("Hana image lookup timed out for {Id}", id);
            return [];
        }

        var images = new List<RemoteImageInfo>();
        foreach (var image in release?.Images ?? [])
        {
            var url = GetImageUrl(config.ScraperBaseUrl, image);
            if (url is null || string.IsNullOrWhiteSpace(image.Kind))
            {
                continue;
            }

            images.Add(new RemoteImageInfo
            {
                ProviderName = Name,
                Type = image.Kind.Equals("banner", StringComparison.OrdinalIgnoreCase) ? ImageType.Backdrop : ImageType.Primary,
                Url = url,
                Width = image.Width,
                Height = image.Height
            });
        }

        return images;
    }

    /// <inheritdoc />
    public Task<HttpResponseMessage> GetImageResponse(string url, CancellationToken cancellationToken) =>
        FetchImageAsync(clients, url, cancellationToken);

    internal static string? GetImageUrl(string baseUrl, ScraperClient.Image image)
    {
        var directory = GetImageDirectory(baseUrl);
        if (directory is null)
        {
            return null;
        }

        var fileName = Path.GetFileName(image.Path?.Replace('\\', '/'));
        if (!string.IsNullOrWhiteSpace(fileName) && fileName is not "." and not "..")
        {
            return new Uri(directory, Uri.EscapeDataString(fileName)).AbsoluteUri;
        }

        return ResolveImageUrl(directory, image.Url)?.AbsoluteUri;
    }

    internal static async Task<HttpResponseMessage> FetchImageAsync(IHttpClientFactory clients, string url, CancellationToken cancellationToken)
    {
        var config = Plugin.Instance?.Configuration;
        var directory = GetImageDirectory(config?.ScraperBaseUrl);
        var imageUrl = directory is null ? null : ResolveImageUrl(directory, url);
        if (imageUrl is null || config is null)
        {
            return new HttpResponseMessage(HttpStatusCode.NotFound);
        }

        using var http = clients.CreateClient();
        using var request = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        request.CancelAfter(TimeSpan.FromSeconds(Math.Max(5, config.TimeoutSeconds)));
        return await http.GetAsync(imageUrl, request.Token).ConfigureAwait(false);
    }

    private static Uri? GetImageDirectory(string? baseUrl)
    {
        if (string.IsNullOrWhiteSpace(baseUrl)
            || !Uri.TryCreate(baseUrl.TrimEnd('/') + "/", UriKind.Absolute, out var root)
            || root.Scheme is not ("http" or "https"))
        {
            return null;
        }

        return new Uri(root, "images/");
    }

    private static Uri? ResolveImageUrl(Uri directory, string? value)
    {
        if (string.IsNullOrWhiteSpace(value) || !Uri.TryCreate(directory, value, out var image)
            || image.GetLeftPart(UriPartial.Authority) != directory.GetLeftPart(UriPartial.Authority)
            || !image.AbsolutePath.StartsWith(directory.AbsolutePath, StringComparison.Ordinal))
        {
            return null;
        }

        return image;
    }
}
